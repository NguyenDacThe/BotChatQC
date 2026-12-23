import math
from decimal import Decimal

import httpx
import pytest

from minhan.domain import ErrorCode, ServiceError
from minhan.ragflow import HEALTH_COMPONENTS, check_health
from scripts.phase0_api import (
    CHAT_MODEL,
    EMBEDDING_MODEL,
    OPENAI_BASE_URL,
    Phase0Error,
    embedding_dimensions,
    openai_post,
    ragflow_auth_check,
    read_openai_config,
)
from scripts.phase0_smoke import FIXTURES, Indexed, retrieve, verify_raw

pytestmark = pytest.mark.contract


@pytest.mark.parametrize(
    ("status", "body"),
    [(200, {"code": 105}), (401, {"code": 401, "data": [{"id": "unexpected"}]})],
)
async def test_auth_probe_rejects_unrelated_errors_and_data(
    status: int, body: dict[str, object]
) -> None:
    def fake(request: httpx.Request) -> httpx.Response:
        if (
            request.url.path.endswith("/datasets")
            and request.headers.get("authorization") == "Bearer synthetic"
        ):
            return httpx.Response(200, json={"code": 0, "data": []})
        return httpx.Response(status, json=body)

    async with httpx.AsyncClient(
        base_url="http://127.0.0.1:8088", transport=httpx.MockTransport(fake)
    ) as rag:
        report = await ragflow_auth_check(rag, "synthetic")
    assert report["valid"]["pass"]
    assert not any(report[name]["pass"] for name in ("invalid", "missing", "missing_endpoint"))


@pytest.mark.parametrize("code", [105, 401, 500])
async def test_negative_scope_cannot_pass_on_upstream_failure(code: int) -> None:
    async with httpx.AsyncClient(
        base_url="http://127.0.0.1:8088",
        transport=httpx.MockTransport(lambda _: httpx.Response(200, json={"code": code})),
    ) as rag:
        with pytest.raises(Phase0Error, match="retrieval_http"):
            await retrieve(rag, ["a" * 32], ["b" * 32], None)


def test_healthz_dependency_object_rejects_unhealthy_and_error_envelope() -> None:
    healthy = dict.fromkeys(HEALTH_COMPONENTS, "ok")
    check_health(healthy)
    with pytest.raises(ServiceError):
        check_health(healthy | {"doc_engine": "nok"})
    with pytest.raises(ServiceError):
        check_health(healthy | {"code": 100})


def test_openai_profile_gates_key_url_models_and_budget() -> None:
    profile = {
        "LLM_API_KEY": "synthetic",
        "LLM_BASE_URL": OPENAI_BASE_URL,
        "LLM_MODEL": CHAT_MODEL,
        "EMBEDDING_MODEL": EMBEDDING_MODEL,
        "PHASE0_OPENAI_BUDGET_USD": "0.01",
    }
    assert read_openai_config(profile) == ("synthetic", Decimal("0.01"))
    for patch in (
        {"LLM_BASE_URL": "https://example.invalid/v1"},
        {"LLM_API_KEY": ""},
        {"EMBEDDING_MODEL": "different"},
        {"PHASE0_OPENAI_BUDGET_USD": "0"},
        {"PHASE0_OPENAI_BUDGET_USD": "NaN"},
    ):
        with pytest.raises(Phase0Error):
            read_openai_config(profile | patch)


def test_embedding_dimension_validation() -> None:
    body = {"model": EMBEDDING_MODEL, "data": [{"index": 0, "embedding": [0.0] * 1536}]}
    assert embedding_dimensions(body, 1) == 1536
    with pytest.raises(Phase0Error):
        embedding_dimensions(
            {"model": EMBEDDING_MODEL, "data": [{"index": 0, "embedding": [math.inf] * 1536}]},
            1,
        )


@pytest.mark.parametrize(
    ("status", "wanted"),
    [(401, ErrorCode.UPSTREAM_AUTH), (429, ErrorCode.RATE_LIMITED)],
)
async def test_openai_contract_rejects_auth_and_rate_limit(
    status: int,
    wanted: ErrorCode,
) -> None:
    def fake(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/chat/completions"
        return httpx.Response(status, json={"error": {"message": "private diagnostic"}})

    async with httpx.AsyncClient(
        base_url=OPENAI_BASE_URL, transport=httpx.MockTransport(fake)
    ) as api:
        with pytest.raises(ServiceError) as caught:
            await openai_post(api, "/chat/completions", {})
    assert caught.value.code == wanted
    assert "private diagnostic" not in str(caught.value)


async def test_openai_timeout_does_not_retry() -> None:
    attempts = 0

    def timeout(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        raise httpx.ReadTimeout("fixture", request=request)

    async with httpx.AsyncClient(
        base_url=OPENAI_BASE_URL,
        transport=httpx.MockTransport(timeout),
    ) as api:
        with pytest.raises(httpx.ReadTimeout):
            await openai_post(api, "/chat/completions", {})
    assert attempts == 1


async def test_smoke_empty_scope_never_sends_request() -> None:
    def should_not_send(request: httpx.Request) -> httpx.Response:
        pytest.fail(f"unexpected request {request.url.path}")

    async with httpx.AsyncClient(transport=httpx.MockTransport(should_not_send)) as rag:
        with pytest.raises(Phase0Error, match="empty_allowlist"):
            await retrieve(rag, ["a" * 32], [], None)


def test_smoke_rejects_raw_wrong_chunk_or_aggregate() -> None:
    source = Indexed(FIXTURES[0], "a" * 32, "b" * 32)
    chunk = {
        "id": "chunk-1",
        "document_id": source.document_id,
        "dataset_id": source.dataset_id,
        "content": source.fixture.marker,
        "similarity": 0.5,
    }
    assert verify_raw({"data": {"chunks": [chunk], "labels": None, "total": 1}}, source) == 1
    assert verify_raw({"data": {"chunks": [], "doc_aggs": [], "labels": {}, "total": 0}}, None) == 0
    with pytest.raises(Phase0Error, match="unrecognized_retrieval_metadata"):
        verify_raw({"data": {"chunks": [chunk], "labels": {"unexpected": True}}}, source)
    with pytest.raises(Phase0Error, match="unrecognized_source_metadata"):
        verify_raw({"data": {"chunks": [chunk | {"mom_id": "unrelated-parent"}]}}, source)
    with pytest.raises(Phase0Error, match="out_of_scope_chunk"):
        verify_raw({"data": {"chunks": [chunk | {"document_id": "c" * 32}]}}, source)
    with pytest.raises(Phase0Error, match="out_of_scope_aggregate"):
        verify_raw(
            {"data": {"chunks": [chunk], "doc_aggs": [{"doc_id": "c" * 32, "doc_name": "other"}]}},
            source,
        )


async def test_smoke_timeout_does_not_retry() -> None:
    attempts = 0

    def timeout(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        raise httpx.ReadTimeout("fixture", request=request)

    async with httpx.AsyncClient(
        base_url="http://127.0.0.1:8088",
        transport=httpx.MockTransport(timeout),
    ) as rag:
        with pytest.raises(httpx.ReadTimeout):
            await retrieve(rag, ["a" * 32], ["b" * 32], None)
    assert attempts == 1
