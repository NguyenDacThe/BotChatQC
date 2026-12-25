import asyncio
import logging
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import httpx
import pytest

from minhan.chat import FixturePipeline
from minhan.config import IsolatedSettings
from minhan.domain import NEUTRAL_REFUSAL, build_scope
from minhan.llm import Budget
from minhan.main import create_app, session_id
from minhan.ragflow import RAGFlowGateway
from minhan.security import hash_token
from tests.helpers import (
    AS_OF,
    EXCERPT,
    PASSWORD,
    QUESTION,
    TOKEN,
    USER,
    ExtractiveVerifier,
    FixtureModel,
    FixtureRepo,
    chunk,
    record,
)
from tests.semantic_fixtures import policy_plan

pytestmark = [pytest.mark.e2e, pytest.mark.security]
BODY = {"persona": "P-01", "session_id": session_id(hash_token(TOKEN)), "question": QUESTION}
HEADERS = {"Authorization": "Bearer " + TOKEN}


def app_settings() -> IsolatedSettings:
    return IsolatedSettings(app_env="test")


def client_for(
    repo: FixtureRepo,
    respond: httpx.MockTransport | None = None,
    model: FixtureModel | None = None,
    *,
    trace: bool = False,
) -> httpx.AsyncClient:
    settings = app_settings().model_copy(update={"langfuse_enabled": trace})
    pipeline = None
    if respond is not None and model is not None:
        pipeline = FixturePipeline(
            RAGFlowGateway(settings, transport=respond),
            model,
            ExtractiveVerifier(),
            Budget(0.8, 2, 12000, 800, Decimal("0")),
            policy_plan,
        )
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=create_app(settings, repository=repo, pipeline=pipeline)),
        base_url="http://test",
    )


def authenticated_repo() -> FixtureRepo:
    repo = FixtureRepo()
    repo.sessions[hash_token(TOKEN)] = datetime.now(UTC) + timedelta(minutes=1)
    return repo


async def test_auth_chat_and_source_fail_closed() -> None:
    denied = record("SYN-02", bucket="G-BGD")
    repo = FixtureRepo(entries=(record(), denied))
    async with client_for(repo) as client:
        assert (await client.get("/health")).status_code == 200
        assert (await client.get("/ready")).status_code == 503
        assert (await client.get("/openapi.json")).status_code == 200
        assert (await client.post("/api/v1/chat", json={"question": QUESTION})).status_code == 401
        assert (await client.get("/api/v1/documents/SYN-01/source")).status_code == 401
        wrong = await client.post(
            "/api/v1/auth/login", json={"username": "synthetic", "password": "wrong"}
        )
        assert wrong.status_code == 401
        login = await client.post(
            "/api/v1/auth/login", json={"username": "synthetic", "password": PASSWORD}
        )
        assert login.status_code == 200
        assert login.json()["persona"] == "P-01"
        token = login.json()["access_token"]
        assert token not in repo.sessions and hash_token(token) in repo.sessions
        headers = {"Authorization": f"Bearer {token}"}
        assert (await client.get("/api/v1/auth/me", headers=headers)).json()["persona_id"] == "P-01"
        assert (
            await client.post("/api/v1/chat", headers=headers, json={"question": QUESTION})
        ).status_code == 422
        assert (await client.get("/api/v1/versions", headers=headers)).json()[
            "contract_version"
        ] == "0.1"
        documents = await client.get("/api/v1/documents", headers=headers)
        assert [item["doc_id"] for item in documents.json()] == ["SYN-01"]
        unknown = await client.get("/api/v1/documents/unknown/source", headers=headers)
        forbidden = await client.get("/api/v1/documents/SYN-02/source", headers=headers)
        assert unknown.status_code == forbidden.status_code == 404
        assert unknown.json() | {"request_id": ""} == forbidden.json() | {"request_id": ""}
        assert forbidden.json()["message"] == NEUTRAL_REFUSAL
        assert (
            await client.get("/api/v1/documents/SYN-01/source", headers=headers)
        ).status_code == 503
        invalid = await client.post(
            "/api/v1/chat", headers=headers, json={"question": QUESTION, "role": "P-07"}
        )
        assert invalid.status_code == 422 and QUESTION not in invalid.text
        assert (
            await client.post(
                "/api/v1/chat",
                headers=headers,
                json=BODY | {"session_id": login.json()["session_id"]},
            )
        ).status_code == 503
        assert (await client.post("/api/v1/auth/logout", headers=headers)).status_code == 204
        assert (await client.get("/api/v1/auth/me", headers=headers)).status_code == 401


async def test_mock_only_grounded_reply_with_server_citation() -> None:
    repo = authenticated_repo()
    scope = build_scope(USER, 1, AS_OF, repo.entries)
    assert scope is not None
    model = FixtureModel()
    http = httpx.MockTransport(
        lambda _: httpx.Response(
            200,
            json={
                "code": 0,
                "data": {"chunks": [chunk(scope)]},
            },
        )
    )
    async with client_for(repo, http, model) as client:
        result = await client.post("/api/v1/chat", headers=HEADERS, json=BODY)
        assert (await client.get("/ready")).status_code == 503
    assert result.status_code == 200
    body = result.json()
    assert body["answer"] == EXCERPT and body["status"] == "answered"
    assert result.headers["x-request-id"] == body["request_id"]
    assert body["citations"][0]["version_id"] == str(scope.mappings[0].version_id)
    assert body["citations"][0]["doc_id"] == "SYN-01"
    assert "chunk-1" not in result.text
    assert model.calls == 1


@pytest.mark.parametrize(
    "problem",
    [
        "wrong_doc",
        "wrong_dataset",
        "missing_id",
        "wrong_version",
        "foreign_aggregate",
        "raw_title",
        "extra_metadata",
        "image",
        "duplicate",
        "invalid_score",
    ],
)
async def test_unsafe_retrieval_aborts_before_model(
    problem: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    repo = authenticated_repo()
    scope = build_scope(USER, 1, AS_OF, repo.entries)
    assert scope is not None
    safe = chunk(scope)
    raw = chunk(scope, chunk_id="second")
    secret = "forbidden-fixture-marker"
    data: dict[str, object] = {"chunks": [safe, raw]}
    match problem:
        case "wrong_doc":
            raw["document_id"] = secret
        case "wrong_dataset":
            raw["dataset_id"] = secret
        case "missing_id":
            del raw["document_id"]
        case "wrong_version":
            raw["document_metadata"] = {"logical_id": "SYN-01", "version_id": secret}
        case "foreign_aggregate":
            data["doc_aggs"] = [{"doc_id": secret, "doc_name": secret, "count": 1}]
        case "raw_title":
            raw["document_keyword"] = secret
        case "extra_metadata":
            data["metadata"] = {"title": secret}
        case "image":
            raw["image_id"] = secret
        case "duplicate":
            raw["id"] = safe["id"]
        case "invalid_score":
            raw["similarity"] = "nan"
    http = httpx.MockTransport(lambda _: httpx.Response(200, json={"code": 0, "data": data}))
    model = FixtureModel()
    with caplog.at_level(logging.INFO, logger="minhan.request"):
        async with client_for(repo, http, model) as client:
            result = await client.post(
                "/api/v1/chat", headers=HEADERS, json=BODY | {"question": secret}
            )
    assert result.status_code == 503 and model.calls == 0
    assert "outcome=unsafe_response" in caplog.text
    assert all(
        value not in result.text and value not in caplog.text
        for value in (secret, TOKEN, EXCERPT, "chunk-1")
    )


async def test_no_scope_refuses_without_http_or_model() -> None:
    repo = authenticated_repo()
    repo.entries = (replace(record(), rule=None),)

    def fail(_: httpx.Request) -> httpx.Response:
        pytest.fail("No RAGFlow request is permitted")

    model = FixtureModel()
    async with client_for(repo, httpx.MockTransport(fail), model) as client:
        result = await client.post("/api/v1/chat", headers=HEADERS, json=BODY)
    assert result.status_code == 200
    assert result.json()["status"] == result.json()["response_type"] == "refused"
    assert result.json()["answer"] == NEUTRAL_REFUSAL
    assert model.calls == 0


async def test_scope_revoked_during_retrieval_drops_evidence() -> None:
    repo = authenticated_repo()
    scope = build_scope(USER, 1, AS_OF, repo.entries)
    assert scope is not None
    started, resume = asyncio.Event(), asyncio.Event()

    async def respond(_: httpx.Request) -> httpx.Response:
        started.set()
        await resume.wait()
        return httpx.Response(200, json={"code": 0, "data": {"chunks": [chunk(scope)]}})

    model = FixtureModel()
    async with client_for(repo, httpx.MockTransport(respond), model) as client:
        pending = asyncio.create_task(client.post("/api/v1/chat", headers=HEADERS, json=BODY))
        await asyncio.wait_for(started.wait(), 0.5)
        repo.epoch += 1
        resume.set()
        result = await pending
    assert result.status_code == 503
    assert model.calls == 0 and EXCERPT not in result.text


async def test_revocation_during_generation_drops_answer() -> None:
    from minhan.domain import Evidence

    repo = authenticated_repo()
    scope = build_scope(USER, 1, AS_OF, repo.entries)
    assert scope is not None
    started, resume = asyncio.Event(), asyncio.Event()

    class BlockingModel(FixtureModel):
        async def generate(
            self, question: str, evidence: tuple[Evidence, ...], budget: Budget
        ) -> str:
            started.set()
            await resume.wait()
            return await super().generate(question, evidence, budget)

    http = httpx.MockTransport(
        lambda _: httpx.Response(
            200,
            json={
                "code": 0,
                "data": {"chunks": [chunk(scope)]},
            },
        )
    )
    async with client_for(repo, http, BlockingModel()) as client:
        pending = asyncio.create_task(client.post("/api/v1/chat", headers=HEADERS, json=BODY))
        await asyncio.wait_for(started.wait(), 0.5)
        await repo.revoke(hash_token(TOKEN))
        resume.set()
        result = await pending
    assert result.status_code == 503 and EXCERPT not in result.text


async def test_foreign_model_citation_and_query_timeout() -> None:
    repo = authenticated_repo()
    scope = build_scope(USER, 1, AS_OF, repo.entries)
    assert scope is not None
    transport = httpx.MockTransport(
        lambda _: httpx.Response(
            200,
            json={
                "code": 0,
                "data": {"chunks": [chunk(scope)]},
            },
        )
    )
    async with client_for(repo, transport, FixtureModel(foreign_id=True)) as client:
        result = await client.post("/api/v1/chat", headers=HEADERS, json=BODY)
    assert result.status_code == 503 and "foreign" not in result.text

    async def timeout(_: httpx.Request) -> httpx.Response:
        await asyncio.Event().wait()
        pytest.fail("deadline did not cancel transport")

    async with client_for(repo, httpx.MockTransport(timeout), FixtureModel()) as client:
        result = await client.post("/api/v1/chat", headers=HEADERS, json=BODY)
    assert result.status_code == 504 and result.json()["code"] == "timeout"


@pytest.mark.parametrize("metadata", ["missing", "wrong_version", "foreign_group", "locked_chunk"])
async def test_minhan_impersonation_and_metadata(
    metadata: str, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger="minhan.request")
    repo = authenticated_repo()
    repo.user = replace(USER, persona_id="P-08")
    repo.entries = tuple(
        record(f"TL-{i:03}", principal=repo.user, bucket=group)
        for i, group in enumerate(("G-ALL", "G-NS", "G-LOCK"), 1)
    )
    scope = build_scope(repo.user, 1, AS_OF, repo.entries)
    assert scope and len(scope.mappings) == 1
    model = FixtureModel()

    def respond(request: httpx.Request) -> httpx.Response:
        import json

        payload = json.loads(request.content)
        assert payload["dataset_ids"] == ["dataset-G-ALL"]
        assert payload["document_ids"] == ["rf-TL-001"]
        raw = chunk(scope)
        if metadata == "locked_chunk":
            raw.update(dataset_id="dataset-G-LOCK", document_id="rf-TL-003")
        elif metadata == "missing":
            del raw["document_metadata"]
        elif metadata == "wrong_version":
            raw["document_metadata"] = {"logical_id": "TL-001", "version_id": "stale"}
        else:
            raw["document_metadata"] = {
                "logical_id": "TL-001",
                "version_id": str(scope.mappings[0].version_id),
                "group": "G-LOCK",
            }
        return httpx.Response(200, json={"code": 0, "data": {"chunks": [raw]}})

    async with client_for(repo, httpx.MockTransport(respond), model) as client:
        result = await client.post(
            "/api/v1/chat",
            headers=HEADERS,
            json=BODY
            # Exercise the raw ACL gate with a policy query. Direct impersonation
            # is now rejected before retrieval and covered separately.
            | {"persona": "P-08", "question": "Giám đốc có quyền duyệt phép không?"},
        )
        assert "outcome=unsafe_response" in caplog.text
        assert (
            result.status_code == 503
            and result.json()["code"] == "unavailable"
            and model.calls == 0
        )
        assert not any(value in result.text for value in ("G-LOCK", "TL-", "P-07", EXCERPT))


async def test_unknown_persona_cannot_use_or_create_session() -> None:
    repo = authenticated_repo()
    repo.user = replace(USER, persona_id="HR_EMP")
    async with client_for(repo) as client:
        assert (await client.get("/api/v1/auth/me", headers=HEADERS)).status_code == 401
        result = await client.post(
            "/api/v1/auth/login", json={"username": "synthetic", "password": PASSWORD}
        )
        assert result.status_code == 401 and "access_token" not in result.text
