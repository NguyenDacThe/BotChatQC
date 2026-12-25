import asyncio
import logging
import re
import unicodedata
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from time import monotonic
from typing import Annotated, Literal
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

import httpx
from fastapi import Depends, FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import insert, select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import async_sessionmaker
from starlette.exceptions import HTTPException

from minhan.chat import (
    BOT_VERSION,
    ChatReply,
    CitationOrigin,
    FixturePipeline,
    explicit_sources,
    restrict_sources,
    route,
    scoped_question,
)
from minhan.config import Settings
from minhan.db import PostgresRepository, citation_sources, engine_for, request_trace
from minhan.domain import NEUTRAL_REFUSAL, PERSONAS, ErrorCode, Persona, Principal, ServiceError
from minhan.intent import Intent, preflight_question
from minhan.kb import source
from minhan.live import STAGE, STAGES, USAGE, Runtime, historical
from minhan.observability import CURRENT, TraceMiddleware
from minhan.readiness import probe_database, probe_ragflow
from minhan.release import select_versions
from minhan.security import AuthService, Repository, hash_token
from minhan.semantic import QueryPlan

logger = logging.getLogger("minhan.request")
bearer = HTTPBearer(auto_error=False)


class StrictRequest(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", hide_input_in_errors=True)


class Versions(BaseModel):
    model_config = ConfigDict(json_schema_serialization_defaults_required=True)
    contract_version: Literal["0.1"] = "0.1"
    bot_version: str = BOT_VERSION
    kb_version: str | None
    acl_version: str | None


def session_id(token_hash: str) -> str:
    return str(uuid5(NAMESPACE_URL, "minhan:session:" + token_hash))


def vietnam_today() -> date:
    return datetime.now(timezone(timedelta(hours=7))).date()


class ChatRequest(StrictRequest):
    as_of_date: date | None = None

    @field_validator("as_of_date", mode="before")
    @classmethod
    def policy_day(cls, value: object) -> date | None:
        if value is None or type(value) is date:
            return value
        if isinstance(value, str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
            return date.fromisoformat(value)
        raise ValueError("Expected YYYY-MM-DD")

    persona: str = Field(
        pattern=r"^P-0[1-8]$",
        description="Bắt buộc. Đối chiếu với persona của phiên.",
    )
    session_id: str = Field(
        pattern=r"^[0-9a-f-]{36}$",
        description="Bắt buộc. Lấy từ phản hồi login.",
    )
    question: str = Field(min_length=1, max_length=4000, repr=False)

    @field_validator("question")
    @classmethod
    def canonical_question(cls, value: str) -> str:
        if any(
            unicodedata.category(char) in {"Cc", "Cf", "Cs"} and char not in "\r\n\t"
            for char in value
        ):
            raise ValueError("unsupported control character")
        if not value.strip():
            raise ValueError("empty question")
        return unicodedata.normalize("NFC", value)


class LoginRequest(StrictRequest):
    username: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,64}$")
    password: str = Field(min_length=1, max_length=256, repr=False)


class LoginResult(BaseModel):
    persona: Persona
    access_token: str = Field(repr=False)
    token_type: Literal["bearer"]
    session_id: str
    expires_at: str


class IdentityResponse(BaseModel):
    user_id: UUID
    persona_id: Persona


class ErrorResponse(BaseModel):
    request_id: UUID
    status: Literal["error"]
    code: ErrorCode
    message: str


@dataclass(frozen=True)
class Access:
    repo: Repository
    principal: Principal
    token_hash: str = field(repr=False)


_ERROR_DETAILS = {
    ErrorCode.INTERNAL: (500, "Lỗi nội bộ."),
    ErrorCode.AUTH_REQUIRED: (401, "Phiên đăng nhập không hợp lệ. Vui lòng tạo phiên mới."),
    ErrorCode.PERSONA_INVALID: (422, "Persona không hợp lệ."),
    ErrorCode.INVALID_REQUEST: (422, "Dữ liệu yêu cầu không hợp lệ."),
    ErrorCode.NOT_FOUND: (404, NEUTRAL_REFUSAL),
    ErrorCode.RATE_LIMITED: (429, "Vui lòng thử lại sau."),
    ErrorCode.TIMEOUT: (504, "Yêu cầu đã hết thời gian xử lý."),
    ErrorCode.UNAVAILABLE: (503, "Dịch vụ hiện chưa sẵn sàng."),
}


def _error(request: Request, code: ErrorCode) -> JSONResponse:
    if turn := CURRENT.get():
        turn.metadata["error_code"] = code.value
        if code in (ErrorCode.STALE_SCOPE, ErrorCode.AUTH_REQUIRED):
            turn.metadata["acl"] = "DENIED"
        if code == ErrorCode.UNSAFE_RESPONSE:
            turn.metadata["evidence_validation"] = "REJECTED"
    public_code = code if code in _ERROR_DETAILS else ErrorCode.UNAVAILABLE
    status, message = _ERROR_DETAILS[public_code]
    request.state.outcome = code
    return JSONResponse(
        ErrorResponse(
            request_id=request.state.request_id, status="error", code=public_code, message=message
        ).model_dump(mode="json"),
        status_code=status,
        headers={"WWW-Authenticate": "Bearer"} if status == 401 else None,
    )


def create_app(
    settings: Settings | None = None,
    *,
    repository: Repository | None = None,
    pipeline: FixturePipeline | None = None,
) -> FastAPI:
    config = settings if settings is not None else Settings()
    if (repository is not None or pipeline is not None) and (
        config.app_env != "test" or config.live_enabled
    ):
        raise ValueError("injected fixtures require offline APP_ENV=test")
    if pipeline is not None and repository is None:
        raise ValueError("fixture pipeline requires a fixture repository")
    engine = engine_for(config) if config.database_url and repository is None else None
    sessions = async_sessionmaker(engine, expire_on_commit=False) if engine is not None else None
    repo = (
        repository
        if repository is not None
        else (PostgresRepository(sessions, config.policy_as_of) if sessions is not None else None)
    )
    auth = AuthService(repo, config.session_ttl_seconds) if repo is not None else None
    runtime = Runtime.load(config)
    sources = runtime
    if not sources and not config.live_enabled and config.approved_kb_sha256 and engine:
        sources = Runtime.load_sources(config)
    slots = asyncio.Semaphore(config.max_concurrency)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        try:
            yield
        finally:
            if engine is not None:
                await engine.dispose()

    app = FastAPI(
        title="Minh An Policy RAG — REST v0.1",
        description="SRS 1.0 • Contract 0.1. Persona và session_id phải khớp phiên Bearer.",
        version=BOT_VERSION,
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        redirect_slashes=False,
        responses={status: {"model": ErrorResponse} for status, _ in _ERROR_DETAILS.values()},
    )

    @app.middleware("http")
    async def guard_request(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        turn = CURRENT.get()
        request.state.request_id = turn.request_id if turn else uuid4()
        request.state.deadline = asyncio.get_running_loop().time() + config.request_timeout_seconds
        request.state.outcome = "ok"
        start = monotonic()
        try:
            if request.url.path in {"/health", "/ready"}:
                response = await call_next(request)
            else:
                async with asyncio.timeout(config.request_timeout_seconds):
                    async with slots:
                        response = await call_next(request)
        except (TimeoutError, httpx.TimeoutException):
            response = _error(request, ErrorCode.TIMEOUT)
        except (SQLAlchemyError, httpx.HTTPError, OSError):
            response = _error(request, ErrorCode.UNAVAILABLE)
        except Exception:
            # Exceptions can embed SQL parameters, paths, or remote bodies.
            response = _error(request, ErrorCode.INTERNAL)
        response.headers["X-Request-ID"] = str(request.state.request_id)
        response.headers["Cache-Control"] = "no-store"
        logger.info(
            "request_id=%s status=%d outcome=%s elapsed_ms=%d",
            request.state.request_id,
            response.status_code,
            request.state.outcome,
            (monotonic() - start) * 1000,
        )
        return response

    app.add_middleware(
        TraceMiddleware,
        profile=config.profile_id,
        version=BOT_VERSION,
        enabled=config.langfuse_enabled,
    )

    @app.exception_handler(ServiceError)
    async def service_error(request: Request, exc: ServiceError) -> JSONResponse:
        return _error(request, exc.code)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
        if request.url.path == "/api/v1/chat" and any(
            error["loc"] == ("body", "persona") for error in exc.errors()
        ):
            return _error(request, ErrorCode.PERSONA_INVALID)
        return _error(request, ErrorCode.INVALID_REQUEST)

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, exc: HTTPException) -> JSONResponse:
        if exc.status_code == 404:
            return _error(request, ErrorCode.NOT_FOUND)
        if exc.status_code == 405:
            response = _error(request, ErrorCode.INVALID_REQUEST)
            response.status_code = 405
            if exc.headers and "Allow" in exc.headers:
                response.headers["Allow"] = exc.headers["Allow"]
            return response
        return _error(request, ErrorCode.INVALID_REQUEST)

    async def request_repository() -> AsyncIterator[Repository | None]:
        if sessions is None:
            yield repository
        else:
            async with sessions() as session:
                yield PostgresRepository(sessions, config.policy_as_of, session=session)

    async def require_access(
        request: Request,
        credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
        request_repo: Annotated[Repository | None, Depends(request_repository)],
    ) -> Access:
        if (
            len(request.headers.getlist("authorization")) != 1
            or credentials is None
            or not re.fullmatch(r"[a-zA-Z0-9_-]{43}", credentials.credentials)
        ):
            raise ServiceError(ErrorCode.AUTH_REQUIRED)
        if request_repo is None:
            raise ServiceError(ErrorCode.UNAVAILABLE)
        token_hash = hash_token(credentials.credentials)
        principal = await request_repo.principal(token_hash)
        if principal is None or not principal.active or principal.persona_id not in PERSONAS:
            raise ServiceError(ErrorCode.AUTH_REQUIRED)
        return Access(request_repo, principal, token_hash)

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/ready")
    async def ready(request: Request) -> JSONResponse:
        if config.live_enabled:
            db_status = ragflow_status = "FAIL_READINESS_DEADLINE"
            try:
                async with asyncio.timeout(config.request_timeout_seconds):
                    db_status, ragflow_status = await asyncio.gather(
                        probe_database(config, engine), probe_ragflow(config)
                    )
            except TimeoutError:
                pass
            if (
                runtime
                and db_status == ragflow_status == "PASS"
                and isinstance(repo, PostgresRepository)
                and await runtime.verified(repo)
                and await runtime.dependencies_ready()
            ):
                return JSONResponse({"status": "ready", "profile": "live"})
            logger.debug(
                "request_id=%s db=%s ragflow=%s generation=UNAVAILABLE",
                request.state.request_id,
                db_status,
                ragflow_status,
            )
            return _error(request, ErrorCode.UNAVAILABLE)
        return _error(request, ErrorCode.UNAVAILABLE)

    @app.post("/api/v1/auth/login", response_model=LoginResult)
    async def login(
        body: LoginRequest, request_repo: Annotated[Repository | None, Depends(request_repository)]
    ) -> dict[str, str]:
        if auth is None or request_repo is None:
            raise ServiceError(ErrorCode.UNAVAILABLE)
        session = await auth.login(body.username, body.password, repository=request_repo)
        return {
            "access_token": session.token,
            "persona": session.persona,
            "session_id": session_id(hash_token(session.token)),
            "token_type": "bearer",
            "expires_at": session.expires_at.isoformat(),
        }

    @app.get("/api/v1/auth/me", response_model=IdentityResponse)
    async def me(access: Annotated[Access, Depends(require_access)]) -> dict[str, str]:
        return {"user_id": str(access.principal.user_id), "persona_id": access.principal.persona_id}

    @app.post("/api/v1/auth/logout", status_code=204)
    async def logout(access: Annotated[Access, Depends(require_access)]) -> Response:
        await access.repo.revoke(access.token_hash)
        return Response(status_code=204)

    @app.get("/api/v1/documents")
    async def documents(access: Annotated[Access, Depends(require_access)]) -> list[dict[str, str]]:
        if config.live_enabled and (
            not runtime
            or not isinstance(access.repo, PostgresRepository)
            or not await runtime.verified(access.repo)
        ):
            raise ServiceError(ErrorCode.UNAVAILABLE)
        scope = await access.repo.scope(access.token_hash, access.principal)
        if await access.repo.principal(access.token_hash) != access.principal:
            raise ServiceError(ErrorCode.AUTH_REQUIRED)
        if await access.repo.scope(access.token_hash, access.principal) != scope:
            raise ServiceError(ErrorCode.STALE_SCOPE)
        return (
            [
                {"doc_id": item.logical_id, "version_id": str(item.version_id)}
                for item in scope.mappings
            ]
            if scope
            else []
        )

    @app.get("/api/v1/documents/{doc_id}/source")
    async def document_source(
        doc_id: str,
        request: Request,
        access: Annotated[Access, Depends(require_access)],
        request_id: UUID | None = None,
        citation_id: UUID | None = None,
    ) -> Response:
        missing = ServiceError(ErrorCode.NOT_FOUND)
        repo = access.repo
        if not sources or not isinstance(repo, PostgresRepository):
            if config.live_enabled:
                raise ServiceError(ErrorCode.UNAVAILABLE)
            allowed = await repo.scope(access.token_hash, access.principal)
            if not allowed or not any(m.logical_id == doc_id for m in allowed.mappings):
                raise missing
            raise ServiceError(ErrorCode.UNAVAILABLE)
        if set(request.query_params) - {"citation_id", "request_id"} or len(
            request.query_params.multi_items()
        ) != len(request.query_params):
            raise missing
        binding = None
        if request_id or citation_id:
            if not request_id or not citation_id:
                raise missing
            lookup = (
                select(citation_sources)
                .join(request_trace)
                .where(
                    citation_sources.c.citation_id == citation_id,
                    citation_sources.c.request_id == request_id,
                    citation_sources.c.token_hash == access.token_hash,
                    citation_sources.c.release_pin == sources.release.fingerprint,
                    request_trace.c.user_id == access.principal.user_id,
                    request_trace.c.outcome == "ok",
                )
            )
            async with repo.transaction() as conn:
                binding = (await conn.execute(lookup)).one_or_none()
            if (
                not binding
                or not binding.reference_date
                or not binding.chunk_id
                or not binding.witness
            ):
                raise missing
            repo = repo.for_day(binding.reference_date)
        old = bool(binding and binding.historical)
        scope = await sources.scope(repo, access.token_hash, access.principal, old)
        if not scope:
            raise missing
        permitted = [
            m
            for m in scope.mappings
            if m.logical_id == doc_id and (not binding or binding.version_id == m.version_id)
        ]
        if not permitted:
            raise missing
        if binding:
            pins = [
                f.chunks[binding.chunk_id]
                for f in sources.release.files
                if f.document_id in {m.document_id for m in permitted}
                and f.version_id == binding.version_id
                and binding.chunk_id in f.chunks
            ]
            if len(pins) != 1:
                raise missing
            origin = CitationOrigin(
                repo.reference_date, old, binding.chunk_id, pins[0], binding.witness
            )
            if (
                origin.identifier(
                    binding.request_id, binding.release_pin, binding.version_id, binding.locator
                )
                != citation_id
            ):
                raise missing
        doc = select_versions(sources.corpus, repo.reference_date, old, sources.release).get(doc_id)
        if not doc or access.principal.persona_id not in doc.allowed:
            raise missing
        if doc.kind == "PUBLIC_LAW":
            # Only the exact reviewed provision is published, never a quarantined file.
            excerpts = [
                f.law.excerpt
                for f in sources.release.files
                if binding
                and f.law
                and f.record == doc.record_id
                and f.law.locator == binding.locator
                and any(m.provision_key == f.law.key for m in permitted)
            ]
            if len(excerpts) != 1:
                raise missing
            response = Response(excerpts[0], media_type="text/plain")
        else:
            try:
                content = await asyncio.to_thread(source, sources.settings.dataset_root, doc)
            except (ValueError, OSError):
                raise ServiceError(ErrorCode.UNAVAILABLE) from None
            response = Response(
                content,
                media_type="application/octet-stream",
                headers={"Content-Disposition": "attachment", "X-Content-Type-Options": "nosniff"},
            )
        if binding is not None:
            # The audit outcome or citation may have changed during file I/O.
            async with repo.transaction() as conn:
                if (await conn.execute(lookup)).one_or_none() != binding:
                    raise missing
        if (
            scope != await sources.scope(repo, access.token_hash, access.principal, old)
            or await repo.principal(access.token_hash) != access.principal
        ):
            raise ServiceError(ErrorCode.STALE_SCOPE)
        return response

    @app.get("/api/v1/versions")
    async def versions(access: Annotated[Access, Depends(require_access)]) -> Versions:
        if (
            runtime
            and isinstance(access.repo, PostgresRepository)
            and await runtime.verified(access.repo)
        ):
            return Versions(kb_version=runtime.release.fingerprint, acl_version=runtime.release.acl)
        return Versions(kb_version=None, acl_version=None)

    @app.post("/api/v1/chat")
    async def chat(
        request: Request,
        body: ChatRequest,
        access: Annotated[Access, Depends(require_access)],
    ) -> ChatReply:
        if body.persona != access.principal.persona_id or body.session_id != session_id(
            access.token_hash
        ):
            raise ServiceError(ErrorCode.AUTH_REQUIRED)
        day = body.as_of_date or vietnam_today()
        if isinstance(access.repo, PostgresRepository):
            access = Access(access.repo.for_day(day), access.principal, access.token_hash)
        turn = CURRENT.get()
        if turn:
            turn.metadata.update(
                date_source="request" if body.as_of_date else "system_vn",
                persona=access.principal.persona_id,
                as_of_date=day.isoformat(),
                query_length=len(body.question),
                question_redacted=turn.redact(body.question),
            )
            if runtime:
                turn.metadata.update(
                    kb_version=runtime.release.fingerprint, acl_version=runtime.release.acl
                )
        async with asyncio.timeout_at(request.state.deadline):
            body = body.model_copy(update={"question": preflight_question(body.question)})
            reply = await answer(request, body, access)
            try:
                if (
                    reply.citations
                    and runtime
                    and reply._proof
                    and isinstance(access.repo, PostgresRepository)
                ):
                    bindings = []
                    proof = reply._proof
                    for citation in reply.citations:
                        origin = citation._origin
                        if (
                            not origin
                            or not citation.locator
                            or origin.day != day
                            or origin.historical != proof.historical
                            or origin.identifier(
                                reply.request_id, proof.kb, citation.version_id, citation.locator
                            )
                            != citation.citation_id
                            or not any(
                                f.version_id == citation.version_id
                                and f.document_id in {m.document_id for m in proof.scope.mappings}
                                and f.chunks.get(origin.chunk_id) == origin.chunk_hash
                                for f in runtime.release.files
                            )
                        ):
                            raise ServiceError(ErrorCode.STALE_SCOPE)
                        bindings.append(
                            dict(
                                citation_id=citation.citation_id,
                                request_id=reply.request_id,
                                token_hash=access.token_hash,
                                version_id=citation.version_id,
                                locator=citation.locator,
                                historical=origin.historical,
                                release_pin=proof.kb,
                                reference_date=origin.day,
                                chunk_id=origin.chunk_id,
                                witness=origin.witness,
                            )
                        )
                    async with access.repo.transaction() as conn:
                        await conn.execute(insert(citation_sources), bindings)
                await reauthorize(body, access, reply)
            except (Exception, asyncio.CancelledError):
                # The audit insert precedes this final check. Do not leave a
                # successful outcome behind when publication is denied.
                if isinstance(access.repo, PostgresRepository):
                    async with access.repo.transaction() as conn:
                        await conn.execute(
                            update(request_trace)
                            .where(request_trace.c.request_id == request.state.request_id)
                            .values(outcome="unavailable")
                        )
                raise
            if turn:
                turn.result(reply)
            return reply

    async def reauthorize(body: ChatRequest, access: Access, reply: ChatReply) -> None:
        if await access.repo.principal(access.token_hash) != access.principal:
            raise ServiceError(ErrorCode.AUTH_REQUIRED)
        proof = reply._proof
        if runtime and (
            proof or reply.citations or reply.ranked_chunks or reply.status == "clarification"
        ):
            if (
                not proof
                or not isinstance(access.repo, PostgresRepository)
                or proof.historical != historical(body.question)
                or (proof.kb, proof.acl) != (runtime.release.fingerprint, runtime.release.acl)
            ):
                raise ServiceError(ErrorCode.STALE_SCOPE)
            if turn := CURRENT.get():
                turn.mark("reauthorization")
            # Recheck after the PostgreSQL trace transaction, before publishing evidence.
            current = await runtime.scope(
                access.repo,
                access.token_hash,
                access.principal,
                historical(body.question),
            )
            if (
                not current
                or restrict_sources(
                    current, explicit_sources(scoped_question(body.question, current)[0])
                )
                != proof.scope
            ):
                raise ServiceError(ErrorCode.STALE_SCOPE)
            allowed_ids = {m.document_id for m in proof.scope.mappings}
            records = {
                f.record: f.version_id
                for f in runtime.release.files
                if f.document_id in allowed_ids
            }
            if any(
                records.get(f"{c.doc_id}@{c.version}") != c.version_id for c in reply.citations
            ) or any(f"{r.doc_id}@{r.version}" not in records for r in reply.ranked_chunks):
                raise ServiceError(ErrorCode.STALE_SCOPE)
            if await access.repo.principal(access.token_hash) != access.principal:
                raise ServiceError(ErrorCode.AUTH_REQUIRED)

    async def answer(request: Request, body: ChatRequest, access: Access) -> ChatReply:
        if pipeline is None:
            start = monotonic()
            USAGE.set(None)
            STAGE.set("authorization")
            STAGES.set({})
            outcome = "unavailable"
            try:
                if not runtime:
                    early = route(body.question, request.state.request_id, config.profile_id)
                    if early:
                        outcome = "ok" if early.status == "answered" else "declined"
                        return early
                    raise ServiceError(ErrorCode.UNAVAILABLE)
                if not isinstance(access.repo, PostgresRepository):
                    raise ServiceError(ErrorCode.UNAVAILABLE)
                result = await runtime.answer(
                    access.repo,
                    access.token_hash,
                    access.principal,
                    body.question,
                    request.state.request_id,
                )
                outcome = "ok" if result.status == "answered" else "declined"
                return result
            except (TimeoutError, httpx.TimeoutException, asyncio.CancelledError):
                outcome = "timeout"
                raise
            except ServiceError as error:
                logging.getLogger("minhan.qc.stages").warning(
                    "trace=%s stage=%s code=%s",
                    request.state.request_id,
                    STAGE.get(),
                    error.code.value,
                )
                if error.code == ErrorCode.TIMEOUT:
                    outcome = "timeout"
                raise
            finally:
                times = STAGES.get()
                if outcome in ("timeout", "unavailable"):
                    logging.getLogger("minhan.qc.stages").warning(
                        "trace=%s stage=%s outcome=%s ms=%s",
                        request.state.request_id,
                        STAGE.get(),
                        outcome,
                        times,
                    )
                usage = USAGE.get()
                if usage and (turn := CURRENT.get()):
                    # Report a total only if every dispatched operation returned usage.
                    if any(
                        call in turn.metadata and count not in turn.metadata
                        for call, count in (
                            ("planner_calls", "query_plan_tokens"),
                            ("selector_calls", "selection_tokens"),
                        )
                    ):
                        usage = None
                if usage and (turn := CURRENT.get()):
                    turn.metadata.update(
                        model_usage="OBSERVED", input_tokens=usage[0], output_tokens=usage[1]
                    )
                if isinstance(access.repo, PostgresRepository):
                    async with access.repo.transaction() as conn:
                        await conn.execute(
                            insert(request_trace).values(
                                request_id=request.state.request_id,
                                user_id=access.principal.user_id,
                                profile_id=config.profile_id,
                                outcome=outcome,
                                auth_ms=times.get("authorization"),
                                retrieval_ms=times.get("retrieval"),
                                generation_ms=times.get("generation"),
                                verification_ms=times.get("verification"),
                                input_tokens=usage[0] if usage else None,
                                output_tokens=usage[1] if usage else None,
                                total_ms=int((monotonic() - start) * 1000),
                            )
                        )
        async with asyncio.timeout(pipeline.budget.timeout_seconds):
            query = QueryPlan.parse(body.question)
            if query.intent not in (Intent.POLICY, Intent.PENDING):
                early = route(query, request.state.request_id, config.profile_id)
                if early:
                    return early
            return await pipeline.answer(
                access.repo,
                access.token_hash,
                access.principal,
                body.question,
                request.state.request_id,
                config.profile_id,
            )

    return app
