import asyncio
from dataclasses import replace
from uuid import uuid4

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import text, update

from minhan.config import IsolatedSettings
from minhan.db import engine_for, personas, users
from minhan.domain import Evidence, ServiceError
from minhan.main import create_app
from minhan.ragflow import verify_documents
from scripts.seed_personas import seed
from tests.helpers import AS_OF, PASSWORD, QUESTION, permitted
from tests.test_api import BODY, HEADERS, authenticated_repo, client_for
from tests.test_postgres import fixture_corpus, migrate

pytestmark = pytest.mark.security


async def test_duplicate_authorization_is_ambiguous() -> None:
    async with client_for(authenticated_repo()) as client:
        response = await client.post(
            "/api/v1/chat",
            json=BODY,
            headers=[*HEADERS.items(), ("Authorization", "Bearer invalid")],
        )
    assert response.status_code == 401


def test_boolean_epoch_is_not_a_version() -> None:
    with pytest.raises(ServiceError, match="stale_scope"):
        replace(permitted(), epoch=True)


@pytest.mark.integration
async def test_session_cannot_inherit_new_identity(test_database_dsn: str) -> None:
    settings = IsolatedSettings(app_env="test", database_url=SecretStr(test_database_dsn))
    engine = engine_for(settings)
    await migrate(engine, "head")
    try:
        await seed(
            engine, fixture_corpus(), AS_OF, (("a", "P-08", PASSWORD), ("b", "P-07", PASSWORD))
        )
        app = create_app(settings)
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as client,
        ):

            async def login(name: str) -> tuple[dict[str, str], dict[str, str]]:
                response = await client.post(
                    "/api/v1/auth/login", json={"username": name, "password": PASSWORD}
                )
                assert response.status_code == 200
                body = response.json()
                return {"Authorization": "Bearer " + body["access_token"]}, dict(
                    persona=body["persona"], session_id=body["session_id"], question=QUESTION
                )

            (ha, a), (hb, b) = await asyncio.gather(login("a"), login("b"))
            hc, c = await login("a")
            variants = [
                (ha, b),
                (ha, a | {"session_id": b["session_id"]}),
                (hb, a),
                (hc, a),
                (ha, c),
                (ha, a | {"persona": "P-07"}),
                ({"Authorization": "Bearer " + uuid4().hex + "x" * 11}, a),
            ]
            results = await asyncio.gather(
                *(client.post("/api/v1/chat", headers=h, json=q) for h, q in variants)
            )
            assert [r.status_code for r in results] == [401] * len(variants)
            assert (await client.post("/api/v1/auth/logout", headers=hc)).status_code == 204
            assert (await client.post("/api/v1/chat", headers=hc, json=c)).status_code == 401
            assert (await client.get("/api/v1/auth/me", headers=ha)).json()["persona_id"] == "P-08"
            async with engine.begin() as conn:
                await conn.execute(
                    update(personas).where(personas.c.persona_id == "P-07").values(active=False)
                )
            assert (await client.get("/api/v1/auth/me", headers=hb)).status_code == 401
            async with engine.begin() as conn:
                await conn.execute(
                    update(personas).where(personas.c.persona_id == "P-07").values(active=True)
                )
                await conn.execute(
                    update(users).where(users.c.username == "b").values(active=False)
                )
                await conn.execute(
                    update(users).where(users.c.username == "a").values(persona_id="P-07")
                )
            assert (await client.get("/api/v1/auth/me", headers=hb)).status_code == 401
            assert (await client.get("/api/v1/auth/me", headers=ha)).status_code == 401
            assert (
                await client.post("/api/v1/chat", headers=ha, json=a | {"persona": "P-07"})
            ).status_code == 401
            _, fresh = await login("a")
            assert fresh["persona"] == "P-07"
    finally:
        await migrate(engine, "base", downgrade=True)
        async with engine.begin() as conn:
            await conn.execute(text("DROP TABLE alembic_version"))
        await engine.dispose()


async def test_metadata_total_must_be_integer() -> None:
    m = permitted().mappings[0]
    doc = dict(
        id=m.document_id,
        dataset_id=m.dataset_id,
        name=m.source_name,
        ingestion_status="COMPLETED",
        meta_fields=dict(logical_id=m.logical_id, version_id=str(m.version_id)),
    )
    response = httpx.Response(200, json={"code": 0, "data": {"docs": [doc], "total": True}})
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _: response), base_url="http://test"
    ) as client:
        with pytest.raises(ServiceError, match="unsafe_response"):
            await verify_documents(client, (Evidence(m, "id", "example"),))
