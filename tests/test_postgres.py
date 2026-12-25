from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path, PurePosixPath
from uuid import UUID, uuid4

import httpx
import pytest
from alembic.config import Config
from pydantic import SecretStr
from sqlalchemy import func, inspect, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine

from alembic import command
from minhan.config import IsolatedSettings, Settings
from minhan.db import (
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
from minhan.domain import BUCKETS, PERSONAS
from minhan.main import create_app
from minhan.manifest import BUCKET_COUNTS, ValidatedCorpus, ValidatedDocument, validate
from minhan.security import AuthService, hash_password, hash_token
from scripts.seed_personas import seed
from tests.helpers import AS_OF, PASSWORD

pytestmark = pytest.mark.integration


def fixture_corpus() -> ValidatedCorpus:
    return ValidatedCorpus(
        (
            ValidatedDocument(
                "SYN-01",
                "NS",
                "SYNTHETIC_INTERNAL",
                "Synthetic fixture",
                "G-NS",
                "a" * 64,
                PurePosixPath("01_Kho_tri_thuc/synthetic.pdf"),
                None,
                AS_OF,
                BUCKETS["G-NS"],
            ),
            ValidatedDocument(
                "SYN-02",
                "COMMON",
                "SYNTHETIC_INTERNAL",
                "Synthetic companion",
                "G-ALL",
                "b" * 64,
                PurePosixPath("01_Kho_tri_thuc/companion.pdf"),
                None,
                AS_OF,
                BUCKETS["G-ALL"],
            ),
        ),
        "a" * 64,
    )


@pytest.mark.parametrize("full_matrix", [False, True], ids=["synthetic", "matrix-v2"])
async def test_migration_seed_acl_constraints_and_sessions(
    full_matrix: bool, test_database_dsn: str
) -> None:
    settings = IsolatedSettings(app_env="test", database_url=SecretStr(test_database_dsn))
    corpus = synthetic_matrix(Settings().dataset_root) if full_matrix else fixture_corpus()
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
        staff = await auth.login("test_p-01", PASSWORD)
        staff_hash = hash_token(staff.token)
        principal = await repo.principal(staff_hash)
        assert principal is not None
        assert await repo.scope(staff_hash, principal) is None  # Metadata is staged.
        async with engine.begin() as conn:
            assert await conn.scalar(select(func.count()).select_from(acl)) == len(PERSONAS) * len(
                corpus.documents
            )
            assert await conn.scalar(select(func.count()).select_from(versions)) == len(
                corpus.documents
            )
            version_ids = {r.logical_id: r.version_id for r in await conn.execute(select(versions))}
            for doc in corpus.documents:
                version_id = version_ids[doc.doc_id]
                if doc.bucket == "G-LOCK":
                    with pytest.raises(IntegrityError):
                        async with conn.begin_nested():
                            await conn.execute(
                                update(documents)
                                .where(documents.c.logical_id == doc.doc_id)
                                .values(active=True, current_version_id=version_id)
                            )
                    continue
                await conn.execute(
                    update(versions).where(versions.c.version_id == version_id).values(active=True)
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
                            config_fingerprint=corpus.input_sha256,
                            version_label=first.version,
                            effective_status=first.status,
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
        assert checked == (384 if full_matrix else 16)
        assert await repo.scope("f" * 64, principal) is None
        async with engine.begin() as conn:
            await conn.execute(update(policy).values(epoch=2))
        assert await repo.scope(staff_hash, principal) is None
        assert await repo.principal(staff_hash) is None
        async with engine.begin() as conn:
            await conn.execute(update(policy).values(epoch=1))
        assert await repo.principal(staff_hash) is None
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
            assert (
                await api.post(
                    "/api/v1/auth/login", json={"username": "legacy_fixture", "password": PASSWORD}
                )
            ).status_code == 401
            current_id = uuid4()
            async with engine.begin() as conn:
                assert await conn.scalar(text("SELECT user_id FROM archive_v1.users")) == legacy_id
                await conn.execute(
                    personas.insert().values(
                        persona_id="P-01", department="NS", level="T3", active=True
                    )
                )
                await conn.execute(
                    users.insert().values(
                        user_id=current_id,
                        username="current_fixture",
                        persona_id="P-01",
                        password_hash=hash_password(PASSWORD),
                        active=True,
                    )
                )
            assert (await api.get("/ready")).status_code == 503
            logged_in = await api.post(
                "/api/v1/auth/login",
                json={"username": "current_fixture", "password": PASSWORD},
            )
            assert logged_in.status_code == 200
            token = logged_in.json()["access_token"]
            authenticated = {"Authorization": f"Bearer {token}"}
            assert (await api.get("/api/v1/auth/me", headers=authenticated)).json()[
                "user_id"
            ] == str(current_id)
            chat = await api.post(
                "/api/v1/chat",
                headers=authenticated,
                json={
                    "question": "Câu hỏi giả lập",
                    "persona": "P-01",
                    "session_id": logged_in.json()["session_id"],
                },
            )
            assert chat.status_code == 503 and chat.json()["code"] == "unavailable"
            await check_phase1_constraints(engine, current_id, token)
            assert (await api.post("/api/v1/auth/logout", headers=authenticated)).status_code == 204

            await migrate(engine, "0002_phase1", downgrade=True)
            async with engine.connect() as conn:
                assert await conn.scalar(select(users.c.user_id)) == legacy_id
            await migrate(engine, "0001_p1", downgrade=True)
            assert (await api.get("/ready")).status_code == 503
            await migrate(engine, "head")
            assert (await api.get("/ready")).status_code == 503
            assert await revision_matches(engine)
            async with engine.connect() as conn:
                assert await conn.scalar(text("SELECT user_id FROM archive_v1.users")) == legacy_id
                assert await conn.scalar(select(users.c.user_id)) is None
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
        username="current_fixture",
        persona_id="P-01",
        password_hash=password_hash,
        active=True,
    )
    with pytest.raises(IntegrityError):
        async with repo.transaction() as session:
            await session.execute(
                users.insert().values(
                    user_id=uuid4(),
                    username="rolled_back",
                    persona_id="P-01",
                    password_hash=password_hash,
                    active=True,
                )
            )
            await session.execute(duplicate_user)
    assert await repo.account("rolled_back") is None
    assert await repo.account("current_fixture") is not None

    async with engine.begin() as conn:
        assert await conn.scalar(select(users.c.created_at)) is not None
        assert await conn.scalar(select(sessions.c.created_at)) is not None
        await conn.execute(
            documents.insert().values(
                logical_id="SYN-TEST",
                department="NS",
                kind="SYNTHETIC_INTERNAL",
                title="Synthetic doc",
                bucket="G-ALL",
            )
        )
        first, second = uuid4(), uuid4()
        for version_id, checksum in ((first, "a" * 64), (second, "b" * 64)):
            await conn.execute(
                versions.insert().values(
                    version_id=version_id,
                    logical_id="SYN-TEST",
                    sha256=checksum,
                    version_label="1.0" if version_id == first else "2.0",
                    effective_status="CURRENT",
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
            "bucket": "G-ALL",
            "source_name": "synthetic.pdf",
            "active": True,
        }
        await conn.execute(mappings.insert().values(version_id=first, **physical))
        await conn.execute(
            acl.insert().values(logical_id="SYN-TEST", persona_id="P-01", allowed=True, epoch=1)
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
            personas.insert().values(persona_id="P-01", department="NS", level="T3"),
            sessions.insert().values(
                token_hash=hash_token(token),
                user_id=user_id,
                expires_at=datetime.now(UTC) + timedelta(minutes=1),
            ),
            acl.insert().values(logical_id="SYN-TEST", persona_id="P-01", allowed=False, epoch=1),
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


async def test_minhan_staging_and_version_matrix(test_database_dsn: str) -> None:
    from minhan.config import DEFAULT_DATASET

    root = Settings().dataset_root
    if not root.exists():
        pytest.skip("BLOCKED: local dataset v2 not supplied")
    corpus = validate(root)
    engine = engine_for(IsolatedSettings(app_env="test", database_url=SecretStr(test_database_dsn)))
    try:
        async with engine.connect() as conn:
            assert not await conn.run_sync(lambda c: inspect(c).get_table_names())
        await migrate(engine, "head")
        try:
            if corpus.registry_pin != corpus.input_sha256:
                # A source revision must never bootstrap a fresh registry.
                with pytest.raises(ValueError, match="original_registry_required"):
                    await seed(engine, corpus, AS_OF)
                original = validate(root.with_name(DEFAULT_DATASET.name))
                assert original.input_sha256 == corpus.registry_pin
                assert {
                    (d.record_id, d.registry_sha256, d.registry_source, d.bucket, d.allowed)
                    for d in corpus.documents
                } == {
                    (d.record_id, d.sha256, d.source, d.bucket, d.allowed)
                    for d in original.documents
                }
                corpus = original
            await seed(engine, corpus, AS_OF)
            await seed(engine, corpus, AS_OF)
            async with engine.begin() as conn:
                for table, count in (
                    (personas, 8),
                    (documents, 46),
                    (versions, 48),
                    (acl, 368),
                    (mappings, 0),
                ):
                    assert await conn.scalar(select(func.count()).select_from(table)) == count
                assert not await conn.scalar(select(versions.c.active).where(versions.c.active))
                assert not await conn.scalar(select(documents.c.active).where(documents.c.active))
                pairs = await conn.execute(
                    select(
                        versions.c.logical_id,
                        versions.c.version_label,
                        acl.c.persona_id,
                        acl.c.allowed,
                    ).join(acl, acl.c.logical_id == versions.c.logical_id)
                )
                observed = {(doc, label, p): allow for doc, label, p, allow in pairs}
                assert len(observed) == 384
                assert observed == {
                    (d.doc_id, d.version, p): p in d.allowed
                    for d in corpus.documents
                    for p in PERSONAS
                }
                ends = (
                    (
                        await conn.execute(
                            select(versions.c.effective_to).where(
                                versions.c.effective_status == "EXPIRED"
                            )
                        )
                    )
                    .scalars()
                    .all()
                )
                assert ends == [AS_OF, AS_OF]
                for status in ("LOCKED_DRAFT", "EXPIRED", "LEGAL_REVIEW_REQUIRED"):
                    with pytest.raises(IntegrityError):
                        async with conn.begin_nested():
                            await conn.execute(
                                update(versions)
                                .where(versions.c.effective_status == status)
                                .values(active=True)
                            )
                with pytest.raises(IntegrityError):
                    async with conn.begin_nested():
                        await conn.execute(
                            update(versions)
                            .where(versions.c.effective_status == "CURRENT")
                            .values(version_label="invalid")
                        )
                await conn.execute(
                    update(acl).where(acl.c.persona_id == "P-08").values(allowed=True)
                )
            with pytest.raises(ValueError, match="existing_catalog_conflict"):
                await seed(engine, corpus, AS_OF)
        finally:
            await migrate(engine, "base", downgrade=True)
            async with engine.begin() as conn:
                await conn.exec_driver_sql("DROP TABLE alembic_version")
    finally:
        await engine.dispose()
