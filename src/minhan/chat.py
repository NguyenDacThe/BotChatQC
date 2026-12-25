import re
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import date
from importlib.metadata import version
from typing import Literal
from uuid import UUID, uuid5

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, ValidationError, computed_field

from minhan.domain import (
    NEUTRAL_REFUSAL,
    AuthorizedScope,
    ErrorCode,
    Principal,
    RetrievalPort,
    ServiceError,
)
from minhan.intent import (
    Intent,
    folded,
    independent_questions,
    preflight_question,
    unsafe_content,
)
from minhan.kb import digest
from minhan.llm import Budget, Candidate, ModelPort, VerifierPort
from minhan.observability import CURRENT, mark
from minhan.security import Repository
from minhan.semantic import PlanProposal, QueryPlan


@dataclass(frozen=True)
class CitationOrigin:
    """Private reference to one verified selection. Never sent on the wire."""

    day: date
    historical: bool
    chunk_id: str
    chunk_hash: str
    witness: str

    def identifier(self, request: UUID, release: str, version: UUID, locator: str) -> UUID:
        # Only an integrity cross-check. The session and current ACL are checked independently.
        return uuid5(
            request,
            digest(
                [
                    release,
                    str(version),
                    self.day.isoformat(),
                    self.historical,
                    self.chunk_id,
                    self.chunk_hash,
                    self.witness,
                    locator,
                ]
            ),
        )


class Citation(BaseModel):
    _origin: CitationOrigin | None = PrivateAttr(default=None)
    citation_id: UUID
    doc_id: str
    version_id: UUID
    locator: str | None = None
    version: str | None = None


class RankedChunk(BaseModel):
    rank: int
    doc_id: str
    version: str
    chunk_ref: UUID
    locator: str | None = None


BOT_VERSION = version("minhan-policy-rag")
ResponseType = Literal["answered", "refused", "clarification", "out_of_scope"]


def explicit_sources(question: str) -> set[str]:
    return {"TL-" + n for n in re.findall(r"\btl ?([0-9]+)\b", folded(question))}


def restrict_sources(scope: AuthorizedScope, requested: set[str]) -> AuthorizedScope | None:
    if not requested:
        return scope
    selected = tuple(m for m in scope.mappings if m.logical_id in requested)
    if {m.logical_id for m in selected} != requested:
        return None
    return replace(scope, mappings=selected)


def scoped_question(question: str, scope: AuthorizedScope) -> tuple[str, int]:
    parts = independent_questions(question)
    if not parts:
        return question, 0
    available = [part for part in parts if restrict_sources(scope, explicit_sources(part))]
    if not available or len(available) == len(parts):
        return question, 0
    return " ".join(p.rstrip(" ;?") + "?" for p in available), len(parts) - len(available)


@dataclass(frozen=True)
class SearchProof:
    scope: AuthorizedScope
    historical: bool
    kb: str
    acl: str


class ChatReply(BaseModel):
    _proof: SearchProof | None = PrivateAttr(default=None)

    model_config = ConfigDict(json_schema_serialization_defaults_required=True)
    request_id: UUID
    status: ResponseType
    answer: str
    citations: list[Citation]
    profile_id: str
    bot_version: str = BOT_VERSION
    ranked_chunks: list[RankedChunk] = Field(default_factory=list)

    @computed_field
    def trace_id(self) -> UUID:
        return self.request_id

    @computed_field
    def response_type(self) -> ResponseType:
        return self.status


def route(question: str | QueryPlan, request_id: UUID, profile_id: str) -> ChatReply | None:
    mark("intent")
    intent = (QueryPlan.parse(question) if isinstance(question, str) else question).intent
    if intent == Intent.PENDING:
        # Missing planner is a dependency failure, never authorization to search.
        raise ServiceError(ErrorCode.UNAVAILABLE)
    mark("guardrail")
    if turn := CURRENT.get():
        turn.metadata.update(
            intent=intent.value,
            guardrail={
                Intent.POLICY: "CONTINUE",
                Intent.REJECT: "REJECT",
                Intent.OUTSIDE: "REDIRECT",
                Intent.GREETING: "GREET",
            }[intent],
        )
        turn.metadata["intent_decision"] = turn.metadata["guardrail"]
        if intent != Intent.POLICY:
            turn.decision(intent.value)
    if intent == Intent.POLICY:
        return None
    status: ResponseType = "refused"
    message = NEUTRAL_REFUSAL
    if intent == Intent.GREETING:
        status = "answered"
        message = "Chào bạn! Mình có thể giúp bạn tra cứu chính sách Minh An."
    elif intent == Intent.OUTSIDE:
        status = "out_of_scope"
        message = "Xin lỗi, mình chỉ hỗ trợ hỏi đáp về chính sách nội bộ Minh An."
    mark("render")
    return ChatReply(
        request_id=request_id, status=status, answer=message, citations=[], profile_id=profile_id
    )


@dataclass(frozen=True)
class FixturePipeline:
    retrieval: RetrievalPort
    model: ModelPort
    verifier: VerifierPort
    budget: Budget
    planner: Callable[[str], PlanProposal]

    async def answer(
        self,
        repo: Repository,
        token_hash: str,
        principal: Principal,
        question: str,
        request_id: UUID,
        profile_id: str,
    ) -> ChatReply:
        mark("authorization")
        scope = await repo.scope(token_hash, principal)
        turn = CURRENT.get()
        if turn:
            turn.scope(scope)
        if scope is None:
            if turn:
                turn.decision("NO_AUTHORIZED_SCOPE")
            await self._check(repo, token_hash, principal, None)
            return ChatReply(
                request_id=request_id,
                status="refused",
                answer=NEUTRAL_REFUSAL,
                citations=[],
                profile_id=profile_id,
            )
        question = preflight_question(question)
        requested = explicit_sources(question)
        search = restrict_sources(scope, requested)
        if search is None:
            if turn:
                turn.decision("SOURCE_OUTSIDE_SCOPE")
            return await self._refuse(repo, token_hash, principal, scope, request_id, profile_id)
        query = QueryPlan.bind(question, self.planner(question))
        if early := route(query, request_id, profile_id):
            return early
        question = query.question
        mark("retrieval")
        evidence = await self.retrieval.retrieve(question, search)
        mark("alignment")
        if len({item.chunk_id for item in evidence}) != len(evidence) or any(
            item.mapping not in search.mappings for item in evidence
        ):
            raise ServiceError(ErrorCode.UNSAFE_RESPONSE)
        await self._check(repo, token_hash, principal, scope)
        if (
            not evidence
            or any(unsafe_content(item.excerpt) for item in evidence)
            or sum(len(item.excerpt) for item in evidence) > self.budget.max_context_chars
        ):
            if turn:
                turn.decision("NO_HITS" if not evidence else "UNSAFE_CONTEXT")
            return ChatReply(
                request_id=request_id,
                status="refused",
                answer=NEUTRAL_REFUSAL,
                citations=[],
                profile_id=profile_id,
            )
        if self.budget.max_calls < 2:
            raise ServiceError(ErrorCode.UNAVAILABLE)
        mark("ranking")
        if turn:
            turn.ranked(evidence)
            turn.metadata["model_usage"] = "UNKNOWN"
        mark("generation")
        raw = await self.model.generate(question, evidence, self.budget)
        mark("verification")
        if len(raw) > 16_000:
            raise ServiceError(ErrorCode.UNSAFE_RESPONSE)
        try:
            candidate = Candidate.model_validate_json(raw)
        except ValidationError:
            raise ServiceError(ErrorCode.UNSAFE_RESPONSE) from None
        by_id = {item.chunk_id: item for item in evidence}
        used_ids = {ref for claim in candidate.claims for ref in claim.evidence_ids}
        if not used_ids.issubset(by_id):
            raise ServiceError(ErrorCode.UNSAFE_RESPONSE)
        if requested and requested != {by_id[i].mapping.logical_id for i in used_ids}:
            return await self._refuse(repo, token_hash, principal, scope, request_id, profile_id)
        await self._check(repo, token_hash, principal, scope)
        if any(unsafe_content(claim.text) for claim in candidate.claims):
            return await self._refuse(repo, token_hash, principal, scope, request_id, profile_id)
        if candidate.claims:
            result = await self.verifier.verify(question, candidate, evidence, self.budget)
            if result.supported != (True,) * len(candidate.claims):
                return await self._refuse(
                    repo, token_hash, principal, scope, request_id, profile_id
                )
        await self._check(repo, token_hash, principal, scope)
        if not candidate.claims:
            return ChatReply(
                request_id=request_id,
                status="refused",
                answer=NEUTRAL_REFUSAL,
                citations=[],
                profile_id=profile_id,
            )
        # This test flow has no persisted citation route. IDs are derived per request.
        mark("render")
        from uuid import uuid5

        return ChatReply(
            request_id=request_id,
            status="answered",
            profile_id=profile_id,
            answer=" ".join(claim.text for claim in candidate.claims),
            citations=[
                Citation(
                    citation_id=uuid5(request_id, item.chunk_id),
                    doc_id=item.mapping.logical_id,
                    version_id=item.mapping.version_id,
                )
                for item in evidence
                if item.chunk_id in used_ids
            ],
        )

    async def _refuse(
        self,
        repo: Repository,
        token_hash: str,
        principal: Principal,
        scope: AuthorizedScope,
        request_id: UUID,
        profile_id: str,
    ) -> ChatReply:
        await self._check(repo, token_hash, principal, scope)
        return ChatReply(
            request_id=request_id,
            status="refused",
            answer=NEUTRAL_REFUSAL,
            citations=[],
            profile_id=profile_id,
        )

    @staticmethod
    async def _check(
        repo: Repository,
        token_hash: str,
        principal: Principal,
        scope: AuthorizedScope | None,
    ) -> None:
        if (
            await repo.principal(token_hash) != principal
            or await repo.scope(token_hash, principal) != scope
        ):
            raise ServiceError(ErrorCode.STALE_SCOPE)
