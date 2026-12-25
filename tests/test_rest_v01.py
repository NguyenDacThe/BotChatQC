import json
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import pytest
from fastapi.openapi.models import OpenAPI

from minhan.chat import ChatReply
from minhan.domain import NEUTRAL_REFUSAL
from minhan.main import ChatRequest, ErrorResponse, create_app
from tests.helpers import FixtureModel
from tests.test_api import BODY, HEADERS, app_settings, authenticated_repo, client_for

pytestmark = pytest.mark.contract
WIRE = json.loads((Path(__file__).parent / "fixtures" / "rest_v01.json").read_bytes())


def test_common_chat_schema() -> None:
    spec = create_app(app_settings()).openapi()
    OpenAPI.model_validate(spec)
    chat = spec["paths"]["/api/v1/chat"]["post"]
    models = spec["components"]["schemas"]
    assert set(models["ChatRequest"]["required"]) == {"persona", "session_id", "question"}
    assert ChatRequest.model_validate(WIRE["request"]).as_of_date is not None
    assert set(models["ChatReply"]["properties"]["response_type"]["enum"]) == set(WIRE["business"])
    assert set(WIRE["business"].values()) == {"ANSWER", "REFUSE", "CLARIFY", "OUT_OF_SCOPE"}
    assert {"bot_version", "kb_version", "acl_version"} <= set(models["Versions"]["required"])
    assert not any("trace" in path for path in spec["paths"])
    for code, status in WIRE["errors"].items():
        assert code in models["ErrorCode"]["enum"]
        schema = chat["responses"][str(status)]["content"]["application/json"]["schema"]
        assert schema["$ref"] == "#/components/schemas/ErrorResponse"
        ErrorResponse.model_validate(
            dict(status="error", request_id=uuid4(), code=code, message="error")
        )


@pytest.mark.parametrize("status", list(WIRE["business"]))
def test_response_aliases(status: str) -> None:
    r = ChatReply.model_validate(
        dict(request_id=uuid4(), status=status, answer="fixture", citations=[], profile_id="test")
    )
    data = r.model_dump(mode="json")
    assert data["status"] == data["response_type"] == status
    assert data["trace_id"] == data["request_id"] and data["ranked_chunks"] == []


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ({"persona": None}, "PERSONA_INVALID"),
        ({"persona": "P-99"}, "PERSONA_INVALID"),
        ({"persona": "P-02"}, "auth_required"),
        ({"session_id": str(uuid4())}, "auth_required"),
        ({"as_of_date": "2026-02-29"}, "invalid_request"),
    ],
)
async def test_invalid_request_before_retrieval(change: dict[str, Any], code: str) -> None:
    def unexpected(request: httpx.Request) -> httpx.Response:
        pytest.fail("retrieval before authorization")

    body = {k: v for k, v in (BODY | change).items() if v is not None}
    model = FixtureModel()
    async with client_for(authenticated_repo(), httpx.MockTransport(unexpected), model) as client:
        response = await client.post("/api/v1/chat", headers=HEADERS, json=body)
    assert model.calls == 0
    data = response.json()
    assert response.status_code == WIRE["errors"][code]
    assert data["code"] == code and data["status"] == "error"
    assert data["request_id"] == response.headers["x-request-id"]
    assert NEUTRAL_REFUSAL not in response.text and "answer" not in data


@pytest.mark.parametrize("code", ["unavailable", "timeout"])
async def test_technical_error_is_not_refusal(code: str) -> None:
    def upstream(request: httpx.Request) -> httpx.Response:
        if code == "timeout":
            raise httpx.ReadTimeout("fixture")
        return httpx.Response(500)

    async with client_for(
        authenticated_repo(), httpx.MockTransport(upstream), FixtureModel()
    ) as client:
        response = await client.post("/api/v1/chat", headers=HEADERS, json=BODY)
    error = ErrorResponse.model_validate_json(response.content)
    assert response.status_code == WIRE["errors"][code] and error.code == code
    assert error.status == "error" and NEUTRAL_REFUSAL not in response.text
    assert "answer" not in response.json()
