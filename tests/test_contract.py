import json
from typing import cast

import httpx
import pytest

from minhan.config import IsolatedSettings
from minhan.domain import AuthorizedScope, ErrorCode, ServiceError
from minhan.ragflow import RAGFlowGateway, validate_response
from tests.helpers import QUESTION, chunk, permitted

pytestmark = pytest.mark.contract


def gateway(handler: httpx.MockTransport) -> RAGFlowGateway:
    return RAGFlowGateway(IsolatedSettings(app_env="test"), transport=handler)


def test_v110_smoke_metadata_is_bounded() -> None:
    scope = permitted()
    sample = chunk(scope) | {"doc_type_kwd": "txt", "mom_id": "chunk-1", "row_id": None}
    data = {"chunks": [sample], "labels": None}
    assert len(validate_response({"code": 0, "data": data}, scope)) == 1
    assert validate_response({"code": 0, "data": {"chunks": [], "labels": {}}}, scope) == ()
    for field in ("doc_type_kwd", "mom_id", "row_id"):
        with pytest.raises(ServiceError, match="unsafe_response"):
            validate_response(
                {"code": 0, "data": data | {"chunks": [sample | {field: "other"}]}}, scope
            )
    with pytest.raises(ServiceError, match="unsafe_response"):
        validate_response({"code": 0, "data": data | {"labels": {"other": 1}}}, scope)


async def test_scoped_request_v110_contract() -> None:
    scope = permitted()
    mapping = scope.mappings[0]

    def respond(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        assert request.method == "POST"
        assert request.url.path == "/api/v1/retrieval"
        assert payload["dataset_ids"] == [mapping.dataset_id]
        assert payload["document_ids"] == [mapping.document_id]
        assert payload["question"] == QUESTION
        assert payload["include_knowledge_compilation"] is False
        assert payload["keyword"] is False
        sample = chunk(scope)
        del sample["document_metadata"]  # The documented v1.1.0 example omits this field.
        return httpx.Response(
            200,
            json={
                "code": 0,
                "data": {
                    "chunks": [sample],
                    "total": 1,
                    "doc_aggs": [
                        {"count": 1, "doc_id": mapping.document_id, "doc_name": mapping.source_name}
                    ],
                },
            },
        )

    evidence = await gateway(httpx.MockTransport(respond)).retrieve(QUESTION, scope)
    assert len(evidence) == 1 and evidence[0].mapping == mapping


@pytest.mark.parametrize(
    ("status", "body", "expected"),
    [
        (200, '{"code":102,"message":"raw"}', ErrorCode.UPSTREAM_ERROR),
        (200, '{"code":false,"data":{}}', ErrorCode.UNSAFE_RESPONSE),
        (200, '{"data":{}}', ErrorCode.UNSAFE_RESPONSE),
        (200, '{"code":0,"code":0}', ErrorCode.UNSAFE_RESPONSE),
        (200, "not-json", ErrorCode.UNSAFE_RESPONSE),
        (401, "raw", ErrorCode.UPSTREAM_AUTH),
        (403, "raw", ErrorCode.UPSTREAM_AUTH),
        (429, "raw", ErrorCode.RATE_LIMITED),
        (302, "raw", ErrorCode.UPSTREAM_ERROR),
        (500, "raw", ErrorCode.UPSTREAM_ERROR),
    ],
)
async def test_upstream_failure(status: int, body: str, expected: ErrorCode) -> None:
    adapter = gateway(httpx.MockTransport(lambda _: httpx.Response(status, text=body)))
    with pytest.raises(ServiceError) as exc:
        await adapter.retrieve(QUESTION, permitted())
    assert exc.value.code == expected
    assert "raw" not in str(exc.value)


async def test_timeout_is_typed_and_no_retry() -> None:
    calls = 0

    def timeout(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        raise httpx.ReadTimeout("private-body", request=request)

    with pytest.raises(ServiceError, match="timeout"):
        await gateway(httpx.MockTransport(timeout)).retrieve(QUESTION, permitted())
    assert calls == 1


async def test_offline_and_empty_scope_never_send_http(monkeypatch: pytest.MonkeyPatch) -> None:
    def unexpected(*args: object, **kwargs: object) -> httpx.Response:
        pytest.fail("Unexpected HTTP client")

    monkeypatch.setattr(httpx, "AsyncClient", unexpected)
    with pytest.raises(ServiceError, match="unavailable"):
        await RAGFlowGateway(IsolatedSettings()).retrieve(QUESTION, permitted())
    with pytest.raises(ServiceError, match="stale_scope"):
        await gateway(httpx.MockTransport(unexpected)).retrieve(
            QUESTION, cast(AuthorizedScope, None)
        )
