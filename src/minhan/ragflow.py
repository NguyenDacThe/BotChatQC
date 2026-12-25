import asyncio
import json
from collections import Counter
from collections.abc import Awaitable, Callable
from dataclasses import replace
from typing import Annotated, Any, Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from minhan.config import RAGFLOW_TAG, Settings
from minhan.domain import AuthorizedScope, ErrorCode, Evidence, ProviderError, ServiceError
from minhan.kb import digest
from minhan.observability import CURRENT, mark
from minhan.release import Release

ID = Annotated[str, Field(min_length=1, max_length=128, pattern=r"^[a-zA-Z0-9_-]+$")]
Score = Annotated[float, Field(allow_inf_nan=False)]
Position = Annotated[list[Score], Field(min_length=5, max_length=5)]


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
    doc_type_kwd: Literal["", "txt", "text", "table"] | None = None
    mom_id: ID | Literal[""] | None = None
    row_id: None = None
    highlight: Literal[""] | None = None
    image_id: ID | Literal[""] | None = None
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
    doc_aggs: list[Aggregation] = Field(default_factory=list, max_length=1000)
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


def reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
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
        return json.loads(payload, object_pairs_hook=reject_duplicate_keys)
    except (ValueError, RecursionError):
        raise ServiceError(ErrorCode.UNSAFE_RESPONSE) from None


async def document_pages(
    fetch: Callable[[int], Awaitable[dict[str, Any]]],
) -> list[dict[str, Any]]:
    """Bound inventory scans and reject partial or unstable results."""
    rows: list[dict[str, Any]] = []
    total = None
    for page in range(1, 21):
        data = await fetch(page)
        batch = data["docs"]
        if total is None:
            total = data["total"]
        if (
            type(total) is not int
            or type(data["total"]) is not int
            or not 0 <= total <= 1000
            or total != data["total"]
            or not isinstance(batch, list)
            or len(batch) != min(50, total - len(rows))
        ):
            raise ValueError("unstable_inventory")
        rows.extend(batch)
        if len(rows) == total:
            if len({r["id"] for r in rows}) != total:
                raise ValueError("duplicate_document")
            return rows
    raise ValueError("inventory_limit")


def finalize_ranking(evidence: list[Evidence]) -> tuple[Evidence, ...]:
    """Only permute equal finite scores in their own slots, never promote an unknown."""
    positions: dict[float, list[int]] = {}
    for i, hit in enumerate(evidence):
        if hit.similarity is not None:
            positions.setdefault(hit.similarity, []).append(i)
    result = evidence.copy()
    for slots in positions.values():
        if len(slots) > 1:
            ordered = sorted(
                (evidence[i] for i in slots),
                key=lambda e: (e.mapping.logical_id, e.mapping.version_id, e.chunk_id),
            )
            for index, hit in zip(slots, ordered, strict=True):
                result[index] = hit
    return tuple(result)


def validate_response(
    body: Any, scope: AuthorizedScope, release: Release | None = None
) -> tuple[Evidence, ...]:
    check_envelope(body)
    try:
        data = Envelope.model_validate(body).data
    except ValidationError:
        raise ServiceError(ErrorCode.UNSAFE_RESPONSE) from None
    if release is None and any(m.provision_key for m in scope.mappings):
        raise ServiceError(ErrorCode.STALE_SCOPE)
    pinned = {}
    if release:
        release.check_scope(scope)
        pinned = {f.document_id: f for f in release.files}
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
            or (
                chunk.image_id
                and (release is None or chunk.image_id != f"{chunk.dataset_id}-{chunk.id}")
            )
            or chunk.mom_id not in (None, "", chunk.id)
            or (
                mapping.logical_id.startswith("TL-")
                and chunk.document_metadata is None
                and release is None
            )
            # The v1.1.0 search route may omit custom tags. Require exact independently
            # verified physical membership, source name AND the QA chunk checksum.
            or (
                release is not None
                and (
                    chunk.document_keyword != mapping.source_name
                    or pinned[mapping.document_id].chunks.get(chunk.id) != digest(chunk.content)
                )
            )
            or (
                "document_metadata" in chunk.model_fields_set
                and chunk.document_metadata is None
                and mapping.logical_id.startswith("TL-")
            )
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
        evidence.append(Evidence(mapping, chunk.id, chunk.content, chunk.similarity))
    aggregate_ids: set[str] = set()
    for item in data.doc_aggs:
        mapping = by_doc.get(item.doc_id)
        if (
            mapping is None
            or item.doc_name != mapping.source_name
            or item.doc_id in aggregate_ids
            or (release is None and item.count != counts[item.doc_id])
            or item.count < counts[item.doc_id]
            or (release is not None and item.count > len(pinned[mapping.document_id].chunks))
        ):
            raise ServiceError(ErrorCode.UNSAFE_RESPONSE)
        aggregate_ids.add(item.doc_id)
    if data.total is not None and (
        data.total < len(evidence)
        or (data.total != len(evidence) and (release is None or len(evidence) != 5))
    ):
        raise ServiceError(ErrorCode.UNSAFE_RESPONSE)
    return finalize_ranking(evidence)


async def verify_documents(
    client: httpx.AsyncClient,
    evidence: tuple[Evidence, ...],
    *,
    recheck: Callable[[], Awaitable[None]] | None = None,
) -> None:
    for mapping in dict.fromkeys(e.mapping for e in evidence):
        # Only the idempotent metadata GET may be repeated, within retrieve's
        # original deadline. Never shorten an unsupported or long Retry-After.
        for attempt in range(2):
            async with client.stream(
                "GET",
                f"/api/v1/datasets/{mapping.dataset_id}/documents",
                params={"id": mapping.document_id, "page_size": 1},
            ) as response:
                delay = response.headers.get("Retry-After")
                if (
                    attempt
                    or recheck is None
                    or response.status_code not in (429, 502, 503, 504)
                    or delay not in (None, "0", "1")
                ):
                    body = await read_json(response, 256_000)
                    break
            await asyncio.sleep(int(delay) if delay else 0.1)
            await recheck()
        check_envelope(body)
        try:
            [doc] = body["data"]["docs"]
            if (
                type(body["data"]["total"]) is not int
                or body["data"]["total"] != 1
                or doc["id"] != mapping.document_id
                or doc["dataset_id"] != mapping.dataset_id
                or doc["name"] != mapping.source_name
                or doc["ingestion_status"] != "COMPLETED"
                or doc["meta_fields"]
                != {"logical_id": mapping.logical_id, "version_id": str(mapping.version_id)}
            ):
                raise ValueError
        except (KeyError, TypeError, ValueError):
            raise ServiceError(ErrorCode.UNSAFE_RESPONSE) from None


class RAGFlowGateway:
    """Scoped RAGFlow B0. Network requests require a reviewed release."""

    def __init__(
        self,
        settings: Settings,
        *,
        transport: httpx.MockTransport | None = None,
        release: Release | None = None,
        recheck: Callable[[], Awaitable[None]] | None = None,
    ) -> None:
        if transport is not None and (
            not isinstance(transport, httpx.MockTransport)
            or settings.app_env != "test"
            or settings.live_enabled
        ):
            raise ValueError("mock transport requires offline APP_ENV=test")
        self.settings = settings
        self.transport = transport
        self.release = release
        self.recheck = recheck

    async def neighbors(
        self, scope: AuthorizedScope, first: Evidence, *, tables: bool
    ) -> tuple[Evidence, ...]:
        """Expand one authorized document, validating the entire page against QC pins."""
        m = first.mapping
        s = self.settings
        if (
            not s.live_enabled
            or not s.ragflow_api_key
            or not self.release
            or self.release.fingerprint != s.approved_kb_sha256
            or m not in scope.mappings
        ):
            raise ServiceError(ErrorCode.STALE_SCOPE)
        self.release.check_scope(scope)
        if self.recheck:
            await self.recheck()
        pins = next(f.chunks for f in self.release.files if f.document_id == m.document_id)
        if len(pins) > 20:
            return ()
        if turn := CURRENT.get():
            turn.dispatch(replace(scope, mappings=(m,)), "NEIGHBORS")
        async with httpx.AsyncClient(
            base_url=s.ragflow_base_url,
            headers={"Authorization": "Bearer " + s.ragflow_api_key.get_secret_value()},
            trust_env=False,
            timeout=s.dependency_timeout_seconds,
        ) as client:
            async with client.stream(
                "GET",
                f"/api/v1/datasets/{m.dataset_id}/documents/{m.document_id}/chunks",
                params={"page_size": 20},
            ) as response:
                obj = await read_json(response, 256000)
            check_envelope(obj)
            try:
                rows = obj["data"]["chunks"]
                if (
                    type(obj["data"]["total"]) is not int
                    or obj["data"]["total"] != len(pins)
                    or len(rows) != len(pins)
                    or {r["id"] for r in rows} != set(pins)
                ):
                    raise ValueError
                for r in rows:
                    if (
                        r["dataset_id"] != m.dataset_id
                        or r["document_id"] != m.document_id
                        or r["docnm_kwd"] != m.source_name
                        or type(r["available"]) not in (bool, int)
                        or r["available"] != 1
                        or not isinstance(r["content"], str)
                        or (
                            "document_metadata" in r
                            and r["document_metadata"]
                            != {"logical_id": m.logical_id, "version_id": str(m.version_id)}
                        )
                        or digest(r["content"]) != pins[r["id"]]
                    ):
                        raise ValueError
                return tuple(
                    Evidence(m, r["id"], r["content"])
                    for r in rows
                    if ("<table" in r["content"]) == tables
                )
            except (ValueError, KeyError, TypeError):
                raise ServiceError(ErrorCode.UNSAFE_RESPONSE) from None

    async def retrieve(self, question: str, scope: AuthorizedScope) -> tuple[Evidence, ...]:
        if not isinstance(scope, AuthorizedScope) or not scope.mappings:
            raise ServiceError(ErrorCode.STALE_SCOPE)
        if not self.release and any(m.provision_key for m in scope.mappings):
            raise ServiceError(ErrorCode.STALE_SCOPE)
        if self.settings.expected_ragflow_tag != RAGFLOW_TAG:
            raise ServiceError(ErrorCode.UNAVAILABLE)
        headers = {}
        if self.transport is None:
            key = self.settings.ragflow_api_key
            if (
                not self.settings.live_enabled
                or not key
                or not self.release
                or self.release.fingerprint != self.settings.approved_kb_sha256
            ):
                raise ServiceError(ErrorCode.UNAVAILABLE)
            self.release.check_scope(scope)
            headers["Authorization"] = "Bearer " + key.get_secret_value()
        if self.recheck:
            await self.recheck()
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
        mark("retrieval")
        turn = CURRENT.get()
        if turn:
            turn.query(question, scope)
            turn.metadata["evidence_validation"] = "PENDING"
        try:
            async with asyncio.timeout(self.settings.dependency_timeout_seconds):
                async with (
                    httpx.AsyncClient(
                        base_url=self.settings.ragflow_base_url,
                        transport=self.transport,
                        headers=headers,
                        trust_env=False,
                        follow_redirects=False,
                        timeout=self.settings.dependency_timeout_seconds,
                    ) as client,
                    client.stream("POST", "/api/v1/retrieval", json=request) as response,
                ):
                    body = await read_json(response, 256_000)
                    mark("evidence_validation")
                    evidence = validate_response(body, scope, self.release)
                    if self.release:
                        if self.recheck:
                            await self.recheck()
                        await verify_documents(
                            client,
                            evidence,
                            recheck=self.recheck if self.settings.max_attempts > 1 else None,
                        )
                    if turn:
                        turn.metadata["evidence_validation"] = "VALIDATED" if evidence else "EMPTY"
        except (TimeoutError, httpx.TimeoutException):
            raise ServiceError(ErrorCode.TIMEOUT) from None
        except httpx.HTTPError:
            raise ServiceError(ErrorCode.UPSTREAM_ERROR) from None
        return evidence
