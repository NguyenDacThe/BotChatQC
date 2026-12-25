import asyncio
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import select, text, update

from minhan.config import IsolatedSettings
from minhan.db import PostgresRepository, engine_for, personas, request_trace, users
from minhan.main import create_app
from minhan.security import AuthService, hash_token
from scripts.seed_personas import seed
from tests.helpers import AS_OF, PASSWORD
from tests.test_postgres import fixture_corpus, migrate

pytestmark = [pytest.mark.integration, pytest.mark.security, pytest.mark.regression]


async def test_legacy_and_reenabled_sessions(test_database_dsn: str) -> None:
    engine = engine_for(IsolatedSettings(app_env="test", database_url=SecretStr(test_database_dsn)))
    repo = PostgresRepository(engine, AS_OF)
    auth = AuthService(repo, 120)
    await migrate(engine, "head")
    try:
        await seed(engine, fixture_corpus(), AS_OF, (("staff", "P-07", PASSWORD),))
        await migrate(engine, "0006_provisions", downgrade=True)

        async def token() -> str:
            return hash_token((await auth.login("staff", PASSWORD)).token)

        legacy = await token()
        await migrate(engine, "head")
        assert await repo.principal(legacy) is None
        original = await token()
        account = await repo.account("staff")
        assert account
        async with engine.begin() as conn:
            await conn.execute(update(users).values(persona_id="P-08"))
            pending = asyncio.create_task(
                repo.issue(
                    account.principal,
                    "b" * 64,
                    datetime.now(UTC) + timedelta(minutes=1),
                    verified_hash=account.password_hash,
                )
            )
            await asyncio.sleep(0)
        assert not await pending
        assert await repo.principal(original) is None
        low = await token()
        async with engine.begin() as conn:
            await conn.execute(update(users).values(persona_id="P-07"))
        assert await repo.principal(original) is None
        assert await repo.principal(low) is None
        current = await token()
        async with engine.begin() as conn:
            for active in (False, True):
                await conn.execute(
                    update(personas).where(personas.c.persona_id == "P-07").values(active=active)
                )
        assert await repo.principal(current) is None
        assert await repo.principal(await token()) is not None
    finally:
        await migrate(engine, "base", downgrade=True)
        async with engine.begin() as conn:
            await conn.execute(text("DROP TABLE alembic_version"))
        await engine.dispose()


async def test_revocation_during_audit_cannot_publish_success(test_database_dsn: str) -> None:
    settings = IsolatedSettings(app_env="test", database_url=SecretStr(test_database_dsn))
    engine = engine_for(settings)
    await migrate(engine, "head")
    try:
        await seed(engine, fixture_corpus(), AS_OF, (("staff", "P-08", PASSWORD),))
        async with engine.begin() as conn:
            await conn.execute(
                text("""
            CREATE FUNCTION expire_at_audit() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN
                UPDATE users SET persona_id='P-07' WHERE user_id=NEW.user_id;
                RETURN NEW;
            END $$""")
            )
            await conn.execute(
                text(
                    "CREATE TRIGGER expire_at_audit AFTER INSERT ON request_trace FOR EACH ROW EXECUTE FUNCTION expire_at_audit()"
                )
            )
        app = create_app(settings)
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c,
        ):
            login = (
                await c.post("/api/v1/auth/login", json={"username": "staff", "password": PASSWORD})
            ).json()
            r = await c.post(
                "/api/v1/chat",
                headers={"Authorization": "Bearer " + login["access_token"]},
                json=dict(question="Xin chào", persona="P-08", session_id=login["session_id"]),
            )
            assert r.status_code == 401 and "answer" not in r.json()
            async with engine.connect() as conn:
                assert await conn.scalar(select(request_trace.c.outcome)) == "unavailable"
    finally:
        async with engine.begin() as conn:
            await conn.execute(text("DROP FUNCTION IF EXISTS expire_at_audit() CASCADE"))
        await migrate(engine, "base", downgrade=True)
        async with engine.begin() as conn:
            await conn.execute(text("DROP TABLE alembic_version"))
        await engine.dispose()


async def test_epoch_rollback_and_parallel_reauthentication(test_database_dsn: str) -> None:
    engine = engine_for(IsolatedSettings(app_env="test", database_url=SecretStr(test_database_dsn)))
    repo = PostgresRepository(engine, AS_OF)
    auth = AuthService(repo, 120)

    async def login() -> str:
        return hash_token((await auth.login("epoch-test", PASSWORD)).token)

    await migrate(engine, "head")
    try:
        await seed(engine, fixture_corpus(), AS_OF, (("epoch-test", "P-08", PASSWORD),))
        await migrate(engine, "0008_citation_sources", downgrade=True)
        old = await login()
        assert await repo.principal(old)
        await migrate(engine, "0009_acl_sessions")
        assert await repo.principal(old) is None
        before = await login()
        async with engine.begin() as conn:
            await conn.execute(text("UPDATE policy_state SET epoch=epoch+1"))
            pending = asyncio.create_task(login())
            await asyncio.sleep(0)
        after = await pending
        assert await repo.principal(before) is None and await repo.principal(after)
        async with engine.begin() as conn:
            await conn.execute(text("UPDATE policy_state SET epoch=epoch-1"))
        assert await repo.principal(after) is None and await repo.principal(before) is None
        current = await login()
        assert await repo.principal(current)
        await repo.revoke(current)
        await migrate(engine, "0008_citation_sources", downgrade=True)
        assert await repo.principal(current) is None
        assert await repo.principal(old) is None
        async with engine.connect() as conn:
            assert not await conn.scalar(
                text("SELECT count(*) FROM pg_trigger WHERE tgname='acl_sessions'")
            )
        await migrate(engine, "head")
        assert await repo.principal(await login())
    finally:
        await migrate(engine, "base", downgrade=True)
        async with engine.begin() as conn:
            await conn.execute(text("DROP TABLE alembic_version"))
        await engine.dispose()
