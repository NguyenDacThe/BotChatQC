"""Request-local QC telemetry. Only server-derived metadata crosses this boundary."""

import asyncio
import json
import logging
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from time import monotonic_ns, time_ns
from typing import TYPE_CHECKING, Any
from uuid import UUID, uuid4, uuid5

import httpx
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from minhan.intent import folded

if TYPE_CHECKING:
    from minhan.chat import ChatReply
    from minhan.domain import AuthorizedScope, Evidence

URL = "http://127.0.0.1:3301"
ENV = Path(".env.langfuse")
logger = logging.getLogger("minhan.observability")


@dataclass
class Turn:
    request_id: UUID
    profile: str
    version: str
    start: int = field(default_factory=time_ns)
    clock: int = field(default_factory=monotonic_ns)
    stage: str = "authentication"
    queries: int = 0
    spans: list[tuple[str, int, int]] = field(default_factory=list)
    metadata: dict[str, object] = field(
        default_factory=lambda: dict(
            model_usage="NOT_CALLED",
            cost="UNKNOWN",
            acl="NOT_CHECKED",
            guardrail="NOT_RUN",
            kb_version="UNKNOWN",
            acl_version="UNKNOWN",
            response_type="error",
            evidence_validation="NOT_RUN",
            retrieval_calls=0,
        )
    )

    def mark(self, name: str) -> None:
        if not self.stage or name == self.stage:
            return
        end = self.start + monotonic_ns() - self.clock
        begin = self.spans[-1][2] if self.spans else self.start
        self.spans.append((self.stage, begin, end))
        self.stage = name

    def query(self, question: str) -> None:
        # Never copy user strings. A small controlled vocabulary allows QC to
        # distinguish subqueries without collecting names, secrets or numbers.
        value = " " + folded(question) + " "
        topics = (
            "nghi phep",
            "cong tac",
            "tam ung",
            "luu tru",
            "moi dem",
            "ngay",
            "chi phi",
            "luong",
            "phu cap",
            "bao mat",
            "hieu luc",
        )
        self.metadata[f"query_{self.queries + 1}"] = {
            "length": len(question),
            "topics": [topic for topic in topics if f" {topic} " in value],
        }
        self.queries += 1
        self.metadata["retrieval_calls"] = self.queries

    def scope(self, scope: "AuthorizedScope | None") -> None:
        self.metadata["acl"] = "SCOPED" if scope else "DENIED"
        if scope:
            self.metadata.update(
                epoch=scope.epoch,
                allowed_count=len(scope.mappings),
                scope_refs=[uuid5(self.request_id, m.document_id).hex for m in scope.mappings],
            )

    def ranked(self, evidence: tuple["Evidence", ...]) -> None:
        self.metadata["ranked"] = [
            dict(
                rank=i,
                chunk_ref=uuid5(self.request_id, e.chunk_id).hex,
                document_ref=uuid5(self.request_id, e.mapping.document_id).hex,
            )
            for i, e in enumerate(evidence[:5], 1)
        ]

    def result(self, reply: "ChatReply") -> None:
        self.metadata.update(
            response_type=reply.status,
            citations=[c.citation_id.hex for c in reply.citations],
            answer_length=len(reply.answer),
            answer_kind="SOURCED" if reply.citations else "TEMPLATE",
        )
        if reply.citations:
            self.metadata["acl"] = "REAUTHORIZED"

    def finish(self, status: int) -> None:
        self.mark("")
        if status >= 400:
            self.metadata.update(response_type="error", failed_stage=self.spans[-1][0])
            for name in (
                "ranked",
                "scope_refs",
                "citations",
                "sources",
                "answer_kind",
                "answer_length",
            ):
                self.metadata.pop(name, None)
        self.metadata.update(
            request_id=str(self.request_id),
            profile=self.profile,
            bot_version=self.version,
            http_status=status,
            total_ms=(self.spans[-1][2] - self.start) // 1_000_000,
        )

    def payload(self) -> dict[str, Any]:
        root = uuid4().hex[:16]

        def span(name: str, begin: int, end: int, *, parent: bool = False) -> dict[str, Any]:
            attributes = (
                {
                    "langfuse.observation.metadata." + k: json.dumps(v, ensure_ascii=False)
                    if not isinstance(v, str)
                    else v
                    for k, v in self.metadata.items()
                }
                if parent
                else {}
            )
            attributes["minhan.duration_ms"] = str((end - begin) // 1_000_000)
            result: dict[str, Any] = dict(
                traceId=self.request_id.hex,
                spanId=root if parent else uuid4().hex[:16],
                name=name,
                kind=1,
                startTimeUnixNano=str(begin),
                endTimeUnixNano=str(end),
                attributes=[dict(key=k, value={"stringValue": v}) for k, v in attributes.items()],
            )
            if not parent:
                result["parentSpanId"] = root
            if self.metadata.get("failed_stage") and (
                parent or name == self.metadata["failed_stage"]
            ):
                result["status"] = {"code": 2}
            return result

        spans = [span("minhan.chat", self.start, self.spans[-1][2], parent=True)]
        spans.extend(span(*item) for item in self.spans)
        return {
            "resourceSpans": [
                {
                    "resource": {
                        "attributes": [{"key": "service.name", "value": {"stringValue": "minhan"}}]
                    },
                    "scopeSpans": [{"scope": {"name": "minhan.qc"}, "spans": spans}],
                }
            ]
        }


CURRENT: ContextVar[Turn | None] = ContextVar("minhan_turn", default=None)


def mark(name: str) -> None:
    if turn := CURRENT.get():
        turn.mark(name)


def local_client() -> httpx.AsyncClient:
    if ENV.is_symlink():
        raise ValueError("invalid configuration")
    config = dict(line.split("=", 1) for line in ENV.read_text(encoding="ascii").splitlines())
    return httpx.AsyncClient(
        base_url=URL,
        trust_env=False,
        follow_redirects=False,
        auth=(config["LF_PUBLIC"], config["LF_SECRET"]),
        timeout=2,
    )


async def send(client: httpx.AsyncClient, turn: Turn) -> None:
    response = await client.post(
        "/api/public/otel/v1/traces",
        json=turn.payload(),
        headers={"x-langfuse-ingestion-version": "4"},
    )
    if response.status_code != 200:
        raise ValueError("trace not acknowledged")
    receipt = response.json()
    if receipt == {}:
        return
    # Self-hosted 4.105.0 returns a queue receipt. It contains sensitive
    # fields, so never attach it to telemetry or include it in an exception.
    match receipt:
        case {
            "name": "otel-ingestion-job",
            "id": str(job),
            "data": {
                "name": "otel-ingestion-job",
                "id": str(event),
                "payload": {
                    "ingestionVersion": "4",
                    "authCheck": {"validKey": True, "scope": {"projectId": "minhan-qc"}},
                },
            },
        } if (
            job and event and not {"partialSuccess", "error", "failedReason"}.intersection(receipt)
        ):
            return
    raise ValueError("trace not acknowledged")


async def export(turn: Turn) -> None:
    try:
        async with asyncio.timeout(2), local_client() as client:
            await send(client, turn)
        logger.info("request_id=%s langfuse=ACKNOWLEDGED", turn.request_id)
    except Exception:
        logger.warning("request_id=%s langfuse=UNAVAILABLE", turn.request_id)


class TraceMiddleware:
    def __init__(self, app: ASGIApp, *, profile: str, version: str, enabled: bool) -> None:
        self.app = app
        self.profile = profile
        self.version = version
        self.enabled = enabled

    async def __call__(self, scope: Scope, receive: Receive, respond: Send) -> None:
        if scope["type"] != "http" or scope["path"] != "/api/v1/chat" or scope["method"] != "POST":
            await self.app(scope, receive, respond)
            return
        turn = Turn(uuid4(), self.profile, self.version)
        token = CURRENT.set(turn)
        status = 500

        async def capture(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
            await respond(message)

        try:
            await self.app(scope, receive, capture)
        except asyncio.CancelledError:
            status = 499
            raise
        finally:
            CURRENT.reset(token)
            turn.finish(status)
            if self.enabled:
                await export(turn)
            else:
                logger.info("request_id=%s langfuse=DISABLED", turn.request_id)
