"""Offline gazette revision, with no external parser, model, or RAGFlow dependency."""

import json
import unicodedata
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest
from pydantic import SecretStr
from sqlalchemy import func, select, text, update

from minhan.config import IsolatedSettings
from minhan.db import engine_for, policy, provisions, versions
from minhan.db import ingestion_jobs as jobs
from minhan.kb import acl_hash, digest, job_key, legal_page
from minhan.manifest import GAZETTE, ORIGINAL, WORD, ValidatedCorpus
from minhan.release import CheckedFile, Release, publish
from scripts.ingest import filename, inventory_name, stage
from scripts.ocr_law import checkpoint, extraction_mode
from scripts.revise_sources import candidate, transition
from scripts.seed_personas import seed
from scripts.stage_law import validate_pages
from tests.helpers import AS_OF
from tests.test_law_dev import extract, law, normal
from tests.test_law_dev import receipt as fixture_receipt
from tests.test_postgres import migrate


def receipt(*files: CheckedFile) -> Release:
    return fixture_receipt(*files).model_copy(update={"manifest": ORIGINAL})


revised = replace(law, sha256=digest("gazette"), archived_sha256=law.sha256)
corpus = ValidatedCorpus((normal, law), ORIGINAL)
target = ValidatedCorpus((normal, revised), GAZETTE)
header = "CÔNG BÁO/Số 402/Ngày 16-07-2026"


@pytest.mark.parametrize(
    ("text", "ratio", "expected"),
    [
        ("Điều 6. Thi hành", 0.0, "native"),
        ("�ều 6", 0.0, "damaged"),
        ("", 0.95, "scan"),
        ("", 0.0, "empty"),
        ("abc", 0.0, "inspect"),
        (header + " 18\n", 0.7, "mixed"),
    ],
)
def test_text_first(text: str, ratio: float, expected: str) -> None:
    assert extraction_mode(text, ratio) == expected


def test_table_and_citation_across_running_heads() -> None:
    table = "Bậc thuế\n1\nĐến 120\nĐến 10\n5"
    assert legal_page("2\n" + header + "\n" + unicodedata.normalize("NFD", table)) == table
    assert legal_page(table + "\n" + header) == table + "\n" + header
    r = extract().law
    assert r
    a, b = r.excerpt.split("Không áp dụng")
    pages = [legal_page(header + " 57\n" + a), legal_page("58 " + header + "\nKhông áp dụng" + b)]
    validate_pages(r, pages, previous="Điều 3. Hồ sơ")
    with pytest.raises(ValueError, match="page_mismatch"):
        validate_pages(r, pages[:1])


def test_checkpoint_bound_to_source_and_page(tmp_path: Path) -> None:
    key = job_key(law)
    (tmp_path / "1.json").write_text(json.dumps(dict(text="x", pin=digest([key, 1, "x"]))))
    assert checkpoint(tmp_path, 1, key) == "x"
    assert checkpoint(tmp_path, 2, key) is None
    with pytest.raises(ValueError):
        checkpoint(tmp_path, 1, job_key(revised))


def test_new_hash_invalidates_old_locator() -> None:
    r = extract().law
    assert r and r.covers(law, AS_OF) and not r.covers(revised, AS_OF)
    assert filename(revised) != inventory_name(revised) == filename(law)
    assert acl_hash(corpus) == acl_hash(target)
    assert not r.model_copy(update={"until": AS_OF}).covers(law, AS_OF)


def file_for_internal() -> CheckedFile:
    return CheckedFile(
        record=normal.record_id,
        version_id=uuid4(),
        dataset_id=normal.bucket,
        document_id=normal.doc_id,
        name=filename(normal),
        anchors=True,
        chunks={"chunk": digest(1)},
    )


@pytest.mark.parametrize("bad", ["internal", "archive", "rights", "published", "base"])
def test_reject_unrelated_delta(bad: str) -> None:
    a, b = normal, revised
    if bad == "internal":
        a = replace(normal, sha256=digest("tamper"))
    if bad == "archive":
        b = replace(b, archived_sha256=digest(2))
    if bad == "rights":
        b = replace(b, allowed=frozenset())
    old = (
        receipt(file_for_internal(), extract())
        if bad == "published"
        else receipt(file_for_internal())
    )
    with pytest.raises(ValueError):
        candidate(
            corpus,
            ValidatedCorpus((a, b), target.input_sha256),
            old,
            digest("wrong") if bad == "base" else old.fingerprint,
            AS_OF,
        )


@pytest.mark.integration
@pytest.mark.parametrize("word", [False, True])
async def test_source_revision_round_trip(test_database_dsn: str, word: bool) -> None:
    replacement = replace(revised, source=law.source.with_suffix(".docx")) if word else revised
    revision = ValidatedCorpus((normal, replacement), WORD if word else GAZETTE)
    assert inventory_name(replacement) == filename(law)
    engine = engine_for(IsolatedSettings(app_env="test", database_url=SecretStr(test_database_dsn)))
    await migrate(engine, "head")
    try:
        await seed(engine, corpus, AS_OF)
        async with engine.begin() as conn:
            for doc in corpus.documents:
                v = await conn.scalar(
                    select(versions.c.version_id).where(versions.c.logical_id == doc.doc_id)
                )
                assert v
                if doc == normal:
                    internal_id = v
                else:
                    law_id = v
                await conn.execute(
                    jobs.insert().values(
                        job_id=uuid4(),
                        version_id=v,
                        idempotency_key=job_key(doc),
                        stage="planned",
                        started_at=datetime.now(UTC),
                    )
                )
                await stage(conn, doc, v, doc.bucket, doc.doc_id)
                await conn.execute(
                    update(jobs)
                    .where(jobs.c.version_id == v)
                    .values(stage="quarantined" if doc == law else "parsing")
                )
            f = file_for_internal().model_copy(update={"version_id": internal_id})
            old = receipt(f)
            await publish(conn, corpus, old, old.fingerprint, AS_OF)
            new = candidate(corpus, revision, old, old.fingerprint, AS_OF)
            assert new.files == old.files and old.fingerprint != new.fingerprint
            with pytest.raises(ValueError, match="approval_required"):
                await transition(
                    conn, corpus, revision, old, old.fingerprint, old.fingerprint, AS_OF
                )
            await conn.execute(
                update(jobs).where(jobs.c.stage == "verified").values(stage="failed")
            )
            with pytest.raises(ValueError, match="unreviewed_job"):
                await transition(
                    conn, corpus, revision, old, old.fingerprint, new.fingerprint, AS_OF
                )
            assert await conn.scalar(select(policy.c.corpus_version)) == corpus.input_sha256
            assert await conn.scalar(select(func.count()).select_from(jobs)) == 2
            await conn.execute(
                update(jobs).where(jobs.c.stage == "failed").values(stage="verified")
            )
            for _ in range(2):
                await transition(
                    conn, corpus, revision, old, old.fingerprint, new.fingerprint, AS_OF
                )
            assert await conn.scalar(select(func.count()).select_from(jobs)) == 3
            assert (
                await conn.scalar(select(versions.c.sha256).where(~versions.c.active)) == law.sha256
            )
            assert await conn.scalar(select(policy.c.corpus_version)) == revision.input_sha256
            assert (
                await conn.scalar(
                    select(jobs.c.stage).where(jobs.c.idempotency_key == job_key(replacement))
                )
                == "quarantined"
            )
            with pytest.raises(ValueError, match="stale_policy"):
                await publish(conn, corpus, old, old.fingerprint, AS_OF)
            # The original version is immutable. Only the reviewed derivative
            # may acquire a release pin, and it must cite the replacement PDF.
            item = extract(law_id)
            assert item.law
            review = item.law.model_copy(update={"original": revised.sha256})
            item = item.model_copy(update={"name": review.name, "law": review})
            await conn.execute(
                jobs.insert().values(
                    job_id=uuid4(),
                    version_id=law_id,
                    idempotency_key=review.content_key,
                    stage="indexed_review",
                    started_at=datetime.now(UTC),
                )
            )
            await conn.execute(
                provisions.insert().values(
                    job_key=review.content_key,
                    dataset_id=item.dataset_id,
                    document_id=item.document_id,
                    source_name=item.name,
                    chunk_pin=item.chunk_pin,
                )
            )
            full = new.revise(item)
            await publish(conn, revision, full, full.fingerprint, AS_OF)
            assert await conn.scalar(select(provisions.c.release_pin)) == full.fingerprint
            with pytest.raises(ValueError, match="stale_policy"):
                await transition(
                    conn, revision, corpus, new, new.fingerprint, old.fingerprint, AS_OF
                )
            await publish(conn, revision, new, new.fingerprint, AS_OF)
            assert await conn.scalar(select(provisions.c.release_pin)) is None
            await transition(conn, revision, corpus, new, new.fingerprint, old.fingerprint, AS_OF)
            assert (
                await conn.scalar(select(versions.c.sha256).where(~versions.c.active)) == law.sha256
            )
            assert await conn.scalar(select(policy.c.corpus_version)) == corpus.input_sha256
        await seed(engine, corpus, AS_OF)
    finally:
        await migrate(engine, "base", downgrade=True)
        async with engine.begin() as conn:
            await conn.execute(text("DROP TABLE alembic_version"))
        await engine.dispose()
