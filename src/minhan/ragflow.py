import asyncio
import json
from collections import Counter
from typing import Annotated, Any, Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from minhan.config import RAGFLOW_TAG, Settings
from minhan.domain import AuthorizedScope, ErrorCode, Evidence, ProviderError, ServiceError

ID = Annotated[str, Field(min_length=1, max_length=128, pattern=r"^[a-zA-Z0-9_-]+$")]
Score = Annotated[float, Field(allow_inf_nan=False)]
Position = Annotated[list[int], Field(min_length=5, max_length=5)]


class Contract(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", hide_input_in_errors=True)


class ChunkTags(Contract):
    logical_id: ID
    version_id: ID


class RawChunk(Contract):
    id: ID
    dataset_id: ID
    document_id: ID
    content: str = Field(min_length=1, max_length=12000, repr=False)
    document_keyword: str | None = Field(default=None, repr=False)
    document_metadata: ChunkTags | None = None
    doc_type_kwd: Literal["", "txt", "text"] | None = None
    mom_id: ID | Literal[""] | None = None
    row_id: None = None
    highlight: Literal[""] | None = None
    image_id: Literal[""] | None = None
    important_keywords: list[Literal[""]] = Field(default_factory=list, max_length=10)
    tag_kwd: list[Literal[""]] = Field(default_factory=list, max_length=10)
    positions: list[Position | Literal[""]] = Field(default_factory=list, max_length=100)
    similarity: Score | None = None
    term_similarity: Score | None = None
    vector_similarity: Score | None = None


class Aggregation(Contract):
    doc_id: ID
    doc_name: str = Field(repr=False)
    count: int = Field(ge=1)


class RawData(Contract):
    chunks: list[RawChunk] = Field(max_length=5)
    labels: dict[str, object] | None = Field(default=None, max_length=0)
    doc_aggs: list[Aggregation] = Field(default_factory=list, max_length=48)
    total: int | None = Field(default=None, ge=0)


class Envelope(Contract):
    code: int
    message: Literal["success"] | None = None
    data: RawData


def check_envelope(body: Any) -> None:
    if not isinstance(body, dict) or type(body.get("code")) is not int:
        raise ServiceError(ErrorCode.UNSAFE_RESPONSE)
    if body["code"] != 0:
        raise ProviderError(ErrorCode.UPSTREAM_ERROR)


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


HEALTH_COMPONENTS = ("status", "db", "redis", "doc_engine", "storage", "message_queue")


def check_health(body: Any) -> None:
    """RAGFlow v1.1.0 healthz is a dependency object, unlike the REST API envelope."""
    if not isinstance(body, dict) or any(body.get(name) != "ok" for name in HEALTH_COMPONENTS):
        raise ServiceError(ErrorCode.UNAVAILABLE)
    if "code" in body:
        check_envelope(body)


async def read_json(response: httpx.Response, limit: int) -> Any:
    if response.status_code in (401, 403):
        raise ProviderError(ErrorCode.UPSTREAM_AUTH)
    if response.status_code == 429:
        raise ProviderError(ErrorCode.RATE_LIMITED)
    if response.status_code != 200:
        raise ProviderError(ErrorCode.UPSTREAM_ERROR)
    payload = bytearray()
    async for piece in response.aiter_bytes():
        payload.extend(piece)
        if len(payload) > limit:
            raise ServiceError(ErrorCode.UNSAFE_RESPONSE)
    try:
        return json.loads(payload, object_pairs_hook=_reject_duplicate_keys)
    except (ValueError, RecursionError):
        raise ServiceError(ErrorCode.UNSAFE_RESPONSE) from None


def validate_response(body: Any, scope: AuthorizedScope) -> tuple[Evidence, ...]:
    check_envelope(body)
    try:
        data = Envelope.model_validate(body).data
    except ValidationError:
        raise ServiceError(ErrorCode.UNSAFE_RESPONSE) from None
    by_pair = {(m.dataset_id, m.document_id): m for m in scope.mappings}
    by_doc = {m.document_id: m for m in scope.mappings}
    seen: set[str] = set()
    counts: Counter[str] = Counter()
    evidence: list[Evidence] = []
    for chunk in data.chunks:
        mapping = by_pair.get((chunk.dataset_id, chunk.document_id))
        if (
            mapping is None
            or chunk.id in seen
            or chunk.mom_id not in (None, "", chunk.id)
            or (mapping.logical_id.startswith("TL-") and chunk.document_metadata is None)
            or not chunk.content.strip()
            or (
                chunk.document_keyword is not None and chunk.document_keyword != mapping.source_name
            )
            or (
                chunk.document_metadata is not None
                and (
                    chunk.document_metadata.logical_id != mapping.logical_id
                    or chunk.document_metadata.version_id != str(mapping.version_id)
                )
            )
        ):
            raise ServiceError(ErrorCode.UNSAFE_RESPONSE)
        seen.add(chunk.id)
        counts[chunk.document_id] += 1
        evidence.append(Evidence(mapping, chunk.id, chunk.content))
    aggregate_ids: set[str] = set()
    for item in data.doc_aggs:
        mapping = by_doc.get(item.doc_id)
        if (
            mapping is None
            or item.doc_name != mapping.source_name
            or item.doc_id in aggregate_ids
            or item.count != counts[item.doc_id]
        ):
            raise ServiceError(ErrorCode.UNSAFE_RESPONSE)
        aggregate_ids.add(item.doc_id)
    if data.total is not None and data.total != len(evidence):
        raise ServiceError(ErrorCode.UNSAFE_RESPONSE)
    return tuple(evidence)


class RAGFlowGateway:
    """P1 verifies a narrow documented contract via explicit mock transport."""

    def __init__(self, settings: Settings, *, transport: httpx.MockTransport | None = None) -> None:
        if transport is not None and (
            not isinstance(transport, httpx.MockTransport)
            or settings.app_env != "test"
            or settings.live_enabled
        ):
            raise ValueError("mock transport requires offline APP_ENV=test")
        self.settings = settings
        self.transport = transport

    async def retrieve(self, question: str, scope: AuthorizedScope) -> tuple[Evidence, ...]:
        if not isinstance(scope, AuthorizedScope) or not scope.mappings:
            raise ServiceError(ErrorCode.STALE_SCOPE)
        if self.transport is None or self.settings.expected_ragflow_tag != RAGFLOW_TAG:
            raise ServiceError(ErrorCode.UNAVAILABLE)
        request = {
            "question": question,
            "dataset_ids": sorted({item.dataset_id for item in scope.mappings}),
            "document_ids": sorted(item.document_id for item in scope.mappings),
            "page": 1,
            "page_size": 5,
            "keyword": False,
            "highlight": False,
            "include_knowledge_compilation": False,
            "use_kg": False,
        }
        try:
            async with asyncio.timeout(self.settings.dependency_timeout_seconds):
                async with (
                    httpx.AsyncClient(
                        base_url=self.settings.ragflow_base_url,
                        transport=self.transport,
                        trust_env=False,
                        follow_redirects=False,
                        timeout=self.settings.dependency_timeout_seconds,
                    ) as client,
                    client.stream("POST", "/api/v1/retrieval", json=request) as response,
                ):
                    body = await read_json(response, 256_000)
        except (TimeoutError, httpx.TimeoutException):
            raise ServiceError(ErrorCode.TIMEOUT) from None
        except httpx.HTTPError:
            raise ServiceError(ErrorCode.UPSTREAM_ERROR) from None
        return validate_response(body, scope)
