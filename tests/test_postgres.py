from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path, PurePosixPath
from uuid import UUID, uuid4

import httpx
import pytest
from alembic.config import Config
from pydantic import SecretStr
from sqlalchemy import func, inspect, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine

from alembic import command
from scripts.seed_personas import seed
from tests.helpers import AS_OF, PASSWORD
from vibecoding.config import IsolatedSettings, Settings
from vibecoding.db import (
    PostgresRepository,
    acl,
    documents,
    engine_for,
    eval_runs,
    ingestion_jobs,
    mappings,
    personas,
    policy,
    request_trace,
    revision_matches,
    sessions,
    users,
    versions,
)
from vibecoding.domain import BUCKETS, PERSONAS
from vibecoding.main import create_app
from vibecoding.manifest import BUCKET_COUNTS, ValidatedCorpus, ValidatedDocument, validate
from vibecoding.security import AuthService, hash_password, hash_token

pytestmark = pytest.mark.integration


def fixture_corpus() -> ValidatedCorpus:
    return ValidatedCorpus(
        (
            ValidatedDocument(
                "SYN-01",
                "HR",
                "SYNTHETIC_INTERNAL",
                "Synthetic fixture",
                "vc-hr-team",
                "a" * 64,
                PurePosixPath("01_Kho_tri_thuc/synthetic.pdf"),
                None,
                AS_OF,
                BUCKETS["vc-hr-team"],
            ),
            ValidatedDocument(
                "SYN-02",
                "COMMON",
                "SYNTHETIC_INTERNAL",
                "Synthetic companion",
                "vc-all",
                "b" * 64,
                PurePosixPath("01_Kho_tri_thuc/companion.pdf"),
                None,
                AS_OF,
                BUCKETS["vc-all"],
            ),
        ),
        "a" * 64,
    )


@pytest.mark.parametrize("use_actual_v1", [False, True], ids=["synthetic", "local-v1"])
async def test_migration_seed_acl_constraints_and_sessions(
    use_actual_v1: bool, test_database_dsn: str
) -> None:
    settings = IsolatedSettings(app_env="test", database_url=SecretStr(test_database_dsn))
    corpus = synthetic_matrix(Settings().dataset_root) if use_actual_v1 else fixture_corpus()
    engine = engine_for(settings)
    config = Config("alembic.ini")
    upgraded = False

    try:
        async with engine.begin() as conn:
            names = await conn.run_sync(lambda link: inspect(link).get_table_names())
            if names:
                pytest.fail("Integration database must start empty")

            def migrate(link: object) -> None:
                config.attributes["connection"] = link
                command.upgrade(config, "head")
                command.check(config)

            await conn.run_sync(migrate)
        upgraded = True
        assert await revision_matches(engine)
        accounts = tuple((f"test_{p.lower()}", p, PASSWORD) for p in PERSONAS)
        await seed(engine, corpus, AS_OF, accounts)
        await seed(engine, corpus, AS_OF)
        repo = PostgresRepository(engine, AS_OF)
        auth = AuthService(repo, 120)
        staff = await auth.login("test_hr_emp", PASSWORD)
        staff_hash = hash_token(staff.token)
        principal = await repo.principal(staff_hash)
        assert principal is not None
        assert await repo.scope(staff_hash, principal) is None  # Metadata is staged.
        async with engine.begin() as conn:
            assert await conn.scalar(select(func.count()).select_from(acl)) == len(PERSONAS) * len(
                corpus.documents
            )
            assert await conn.scalar(select(func.count()).select_from(versions)) == 0
            version_ids = {}
            for doc in corpus.documents:
                version_id = uuid4()
                version_ids[doc.doc_id] = version_id
                await conn.execute(
                    versions.insert().values(
                        version_id=version_id,
                        logical_id=doc.doc_id,
                        sha256=doc.sha256,
                        source_relative_path=doc.source.as_posix(),
                        config_fingerprint="c" * 64,
                        effective_from=AS_OF,
                        active=True,
                    )
                )
                await conn.execute(
                    mappings.insert().values(
                        version_id=version_id,
                        dataset_id=f"fixture-{doc.bucket}",
                        document_id=f"fixture-{doc.doc_id}",
                        source_name="fixture.pdf",
                        bucket=doc.bucket,
                        active=True,
                    )
                )
                await conn.execute(
                    update(documents)
                    .where(documents.c.logical_id == doc.doc_id)
                    .values(
                        active=True,
                        current_version_id=version_id,
                    )
                )
            first, second, *_ = corpus.documents
            with pytest.raises(IntegrityError):
                async with conn.begin_nested():
                    await conn.execute(
                        update(documents)
                        .where(documents.c.logical_id == first.doc_id)
                        .values(
                            current_version_id=version_ids[second.doc_id],
                        )
                    )
            with pytest.raises(IntegrityError):
                async with conn.begin_nested():
                    await conn.execute(
                        acl.insert().values(
                            logical_id=first.doc_id,
                            persona_id="UNKNOWN",
                            allowed=True,
                            epoch=1,
                        )
                    )
            with pytest.raises(IntegrityError):
                async with conn.begin_nested():
                    await conn.execute(
                        versions.insert().values(
                            version_id=uuid4(),
                            logical_id=first.doc_id,
                            sha256=first.sha256,
                            source_relative_path=first.source.as_posix(),
                            config_fingerprint="c" * 64,
                            effective_from=AS_OF,
                        )
                    )
            with pytest.raises(IntegrityError):
                async with conn.begin_nested():
                    await conn.execute(
                        update(versions)
                        .where(versions.c.version_id == version_ids[first.doc_id])
                        .values(sha256="d" * 64)
                    )
            with pytest.raises(IntegrityError):
                async with conn.begin_nested():
                    await conn.execute(
                        update(mappings)
                        .where(mappings.c.version_id == version_ids[first.doc_id])
                        .values(document_id=f"fixture-{second.doc_id}")
                    )
            stored = (await conn.execute(select(sessions.c.token_hash))).scalars().all()
            assert stored == [staff_hash] and staff.token not in stored

        checked = 0
        for persona in PERSONAS:
            session = await auth.login(f"test_{persona.lower()}", PASSWORD)
            token_hash = hash_token(session.token)
            subject = await repo.principal(token_hash)
            assert subject is not None
            if subject != principal:
                assert await repo.scope(staff_hash, subject) is None
            scope = await repo.scope(token_hash, subject)
            observed = {item.logical_id for item in scope.mappings} if scope else set()
            assert observed == {doc.doc_id for doc in corpus.documents if persona in doc.allowed}
            checked += len(corpus.documents)
        assert checked == (336 if use_actual_v1 else 14)
        assert await repo.scope("f" * 64, principal) is None
        async with engine.begin() as conn:
            await conn.execute(update(policy).values(epoch=2))
        assert await repo.scope(staff_hash, principal) is None
        await repo.revoke(staff_hash)
        assert await repo.principal(staff_hash) is None
        expired_hash = "e" * 64
        assert await repo.issue(principal, expired_hash, datetime.now(UTC) - timedelta(seconds=5))
        assert await repo.principal(expired_hash) is None
    finally:
        try:
            if upgraded:
                async with engine.begin() as conn:

                    def downgrade(link: object) -> None:
                        config.attributes["connection"] = link
                        command.downgrade(config, "base")

                    await conn.run_sync(downgrade)
                    assert await conn.run_sync(lambda link: inspect(link).get_table_names()) == [
                        "alembic_version"
                    ]
                    await conn.exec_driver_sql("DROP TABLE alembic_version")
        finally:
            await engine.dispose()


def synthetic_matrix(root: Path) -> ValidatedCorpus:
    """Preserve the ACL regression while writing only synthetic metadata into PostgreSQL."""
    [sample, _] = fixture_corpus().documents
    decisions = (
        [(doc.bucket, doc.allowed) for doc in validate(root).documents]
        if root.is_dir()
        else [
            (bucket, BUCKETS[bucket])
            for bucket, count in BUCKET_COUNTS.items()
            for _ in range(count)
        ]
    )
    return ValidatedCorpus(
        tuple(
            replace(
                sample,
                doc_id=f"SYN-{index:02}",
                title=f"Synthetic ACL fixture {index}",
                bucket=bucket,
                sha256=f"{index:064x}",
                source=PurePosixPath(f"01_Kho_tri_thuc/synthetic-{index}.pdf"),
                allowed=allowed,
            )
            for index, (bucket, allowed) in enumerate(decisions, start=1)
        ),
        "d" * 64,
    )


async def migrate(engine: AsyncEngine, version: str, *, downgrade: bool = False) -> None:
    def apply(connection: object) -> None:
        config = Config("alembic.ini")
        config.attributes["connection"] = connection
        if downgrade:
            command.downgrade(config, version)
        else:
            command.upgrade(config, version)
            if version == "head":
                command.check(config)

    async with engine.begin() as conn:
        await conn.run_sync(apply)


async def test_incremental_schema_readiness_and_atomic_rollback(test_database_dsn: str) -> None:
    settings = IsolatedSettings(app_env="test", database_url=SecretStr(test_database_dsn))
    app = create_app(settings)
    engine = engine_for(settings)
    migrated = False
    legacy_id = uuid4()
    try:
        async with engine.connect() as conn:
            assert not await conn.run_sync(lambda link: inspect(link).get_table_names())
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as api,
        ):
            assert (await api.get("/health")).status_code == 200
            assert (await api.get("/ready")).status_code == 503
            await migrate(engine, "0001_p1")
            migrated = True
            async with engine.begin() as conn:
                await conn.execute(
                    personas.insert().values(
                        persona_id="HR_EMP",
                        department="HR",
                        level="EMPLOYEE",
                        active=True,
                    )
                )
                await conn.execute(
                    users.insert().values(
                        user_id=legacy_id,
                        username="legacy_fixture",
                        persona_id="HR_EMP",
                        password_hash=hash_password(PASSWORD),
                        active=True,
                    )
                )
            assert (await api.get("/ready")).status_code == 503
            await migrate(engine, "head")
            assert await revision_matches(engine)
            assert (await api.get("/ready")).json() == {"status": "ready", "profile": "offline"}
            logged_in = await api.post(
                "/api/v1/auth/login",
                json={"username": "legacy_fixture", "password": PASSWORD},
            )
            assert logged_in.status_code == 200
            token = logged_in.json()["access_token"]
            authenticated = {"Authorization": f"Bearer {token}"}
            assert (await api.get("/api/v1/auth/me", headers=authenticated)).json()[
                "user_id"
            ] == str(legacy_id)
            chat = await api.post(
                "/api/v1/chat", headers=authenticated, json={"question": "Câu hỏi giả lập"}
            )
            assert chat.status_code == 503 and chat.json()["code"] == "unavailable"
            await check_phase1_constraints(engine, legacy_id, token)
            assert (await api.post("/api/v1/auth/logout", headers=authenticated)).status_code == 204

            await migrate(engine, "0001_p1", downgrade=True)
            assert (await api.get("/ready")).status_code == 503
            await migrate(engine, "head")
            assert (await api.get("/ready")).status_code == 200
            async with engine.connect() as conn:
                assert await conn.scalar(select(users.c.user_id)) == legacy_id
    finally:
        try:
            if migrated:
                await migrate(engine, "base", downgrade=True)
                async with engine.begin() as conn:
                    assert await conn.run_sync(lambda link: inspect(link).get_table_names()) == [
                        "alembic_version"
                    ]
                    await conn.exec_driver_sql("DROP TABLE alembic_version")
        finally:
            await engine.dispose()


async def check_phase1_constraints(engine: AsyncEngine, user_id: UUID, token: str) -> None:
    repo = PostgresRepository(engine, AS_OF)
    password_hash = hash_password(PASSWORD)
    duplicate_user = users.insert().values(
        user_id=uuid4(),
        username="legacy_fixture",
        persona_id="HR_EMP",
        password_hash=password_hash,
        active=True,
    )
    with pytest.raises(IntegrityError):
        async with repo.transaction() as session:
            await session.execute(
                users.insert().values(
                    user_id=uuid4(),
                    username="rolled_back",
                    persona_id="HR_EMP",
                    password_hash=password_hash,
                    active=True,
                )
            )
            await session.execute(duplicate_user)
    assert await repo.account("rolled_back") is None
    assert await repo.account("legacy_fixture") is not None

    async with engine.begin() as conn:
        assert await conn.scalar(select(users.c.created_at)) is not None
        assert await conn.scalar(select(sessions.c.created_at)) is not None
        await conn.execute(
            documents.insert().values(
                logical_id="SYN-TEST",
                department="HR",
                kind="SYNTHETIC_INTERNAL",
                title="Synthetic doc",
                bucket="vc-all",
            )
        )
        first, second = uuid4(), uuid4()
        for version_id, checksum in ((first, "a" * 64), (second, "b" * 64)):
            await conn.execute(
                versions.insert().values(
                    version_id=version_id,
                    logical_id="SYN-TEST",
                    sha256=checksum,
                    source_relative_path="01_Kho_tri_thuc/synthetic.pdf",
                    config_fingerprint="c" * 64,
                    parser_fingerprint="d" * 64,
                    embedding_fingerprint="e" * 64,
                    effective_from=AS_OF,
                )
            )
        physical = {
            "dataset_id": "synthetic-dataset",
            "document_id": "synthetic-doc",
            "bucket": "vc-all",
            "source_name": "synthetic.pdf",
            "active": True,
        }
        await conn.execute(mappings.insert().values(version_id=first, **physical))
        await conn.execute(
            acl.insert().values(logical_id="SYN-TEST", persona_id="HR_EMP", allowed=True, epoch=1)
        )
        job = {
            "idempotency_key": "fixture-1",
            "version_id": first,
            "stage": "planned",
            "started_at": datetime.now(UTC),
        }
        await conn.execute(ingestion_jobs.insert().values(job_id=uuid4(), **job))
        await conn.execute(
            request_trace.insert().values(
                request_id=uuid4(),
                user_id=user_id,
                profile_id="synthetic",
                outcome="ok",
                total_ms=12,
                input_tokens=20,
                output_tokens=5,
                cost_usd=Decimal("0.000012"),
            )
        )
        await conn.execute(
            eval_runs.insert().values(
                run_id=uuid4(),
                split="synthetic_smoke",
                corpus_version="synthetic",
                model_profile="synthetic",
                config_fingerprint="f" * 64,
                result_count=1,
                artifact_ref="artifacts/local/synthetic.json",
            )
        )
        denied = (
            personas.insert().values(persona_id="HR_EMP", department="HR", level="EMPLOYEE"),
            sessions.insert().values(
                token_hash=hash_token(token),
                user_id=user_id,
                expires_at=datetime.now(UTC) + timedelta(minutes=1),
            ),
            acl.insert().values(logical_id="SYN-TEST", persona_id="HR_EMP", allowed=False, epoch=1),
            mappings.insert().values(version_id=second, **physical),
            ingestion_jobs.insert().values(job_id=uuid4(), **job),
            update(versions)
            .where(versions.c.version_id == first)
            .values(parser_fingerprint="f" * 64),
            request_trace.update().values(cost_usd=Decimal("NaN")),
            eval_runs.update().values(artifact_ref="artifacts/local/../secret"),
        )
        for statement in denied:
            with pytest.raises(IntegrityError):
                async with conn.begin_nested():
                    await conn.execute(statement)
