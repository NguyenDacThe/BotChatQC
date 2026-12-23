"""Stage exactly one operator-reviewed extract. Never publishes or reparses the original."""

import argparse
import asyncio
import hashlib
import io
import json
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path, PurePosixPath
from uuid import uuid4

import httpx
from pypdf import PdfReader
from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncConnection

from minhan.config import Settings
from minhan.db import engine_for, mappings, provisions, versions
from minhan.db import ingestion_jobs as jobs
from minhan.kb import digest, source
from minhan.live import ATTACK
from minhan.manifest import ValidatedDocument, safe_path, validate
from minhan.release import CheckedFile, Provision, Release
from minhan.reserve import reserve
from scripts.ingest import BASE, api, filename, identifier, inventory, poll, save_receipt, upload


def validate_review(root: Path, d: ValidatedDocument, review: Provision, s: Settings) -> None:
    if not review.covers(d, s.policy_as_of) or ATTACK.search(review.excerpt):
        raise ValueError("invalid_review")
    pdf = PdfReader(io.BytesIO(source(s.dataset_root, d)))
    if review.page > len(pdf.pages):
        raise ValueError("invalid_locator")
    if review.ocr_sha256:
        data = safe_path(root, PurePosixPath(review.ocr_sha256)).read_bytes()
        if hashlib.sha256(data).hexdigest() != review.ocr_sha256:
            raise ValueError("ocr_mismatch")
        bundle = json.loads(data)
        if (
            bundle["profile"]["source"] != d.sha256
            or bundle["profile"]["record"] != review.record
            or [p["page"] for p in bundle["pages"]] != list(range(1, len(pdf.pages) + 1))
        ):
            raise ValueError("ocr_provenance")
        page = bundle["pages"][review.page - 1]["text"]
    else:
        page = pdf.pages[review.page - 1].extract_text()
    if " ".join(review.excerpt.split()) not in " ".join(page.split()):
        raise ValueError("page_mismatch")
    for pin in (
        review.approval,
        review.page_review,
        review.transition_review,
        review.amendment_review,
    ):
        blob = safe_path(root, PurePosixPath(pin)).read_bytes()
        if not blob or hashlib.sha256(blob).hexdigest() != pin:
            raise ValueError("missing_review_evidence")


async def stage(
    conn: AsyncConnection,
    c: httpx.AsyncClient,
    s: Settings,
    d: ValidatedDocument,
    review: Provision,
    names: set[str],
) -> CheckedFile:
    if not review.covers(d, s.policy_as_of):
        raise ValueError("invalid_review")
    original = (
        await conn.execute(
            select(mappings)
            .join(versions)
            .where(
                versions.c.logical_id == d.doc_id,
                versions.c.version_label == d.version,
                versions.c.sha256 == d.sha256,
                mappings.c.bucket == d.bucket,
                ~mappings.c.active,
                ~versions.c.active,
            )
        )
    ).one()
    ds = identifier(original.dataset_id)
    names.update(
        (
            await conn.execute(
                select(provisions.c.source_name).where(provisions.c.dataset_id == ds)
            )
        ).scalars()
    )
    names.add(review.name)
    key = review.key
    prior = (
        await conn.execute(select(provisions).where(provisions.c.job_key == key))
    ).one_or_none()
    row = await upload(
        c,
        ds,
        names,
        replace(d, sha256=review.derivative),
        review.excerpt.encode(),
        prior.document_id if prior else None,
        derivative=review.name,
    )
    doc = identifier(row["id"])
    if doc == original.document_id:
        raise ValueError("original_conflict")
    tags = {"logical_id": d.doc_id, "version_id": str(original.version_id)}
    if not row.get("meta_fields") and row["ingestion_status"] == "UNSTART":
        await api(c, "PATCH", f"{BASE}/{ds}/documents/{doc}", json={"meta_fields": tags})
        row = (await inventory(c, ds, names))[review.name]
    if row["id"] != doc or row.get("meta_fields") != tags:
        raise ValueError("metadata_conflict")
    if not prior:
        await conn.execute(
            jobs.insert().values(
                job_id=uuid4(),
                version_id=original.version_id,
                idempotency_key=key,
                stage="uploaded",
                started_at=datetime.now(UTC),
            )
        )
        await conn.execute(
            provisions.insert().values(
                job_key=key, dataset_id=ds, document_id=doc, source_name=review.name
            )
        )
        await conn.commit()
    job = jobs.c.idempotency_key == key
    state = await conn.scalar(
        select(jobs.c.stage).where(job, jobs.c.version_id == original.version_id)
    )
    if state == "uploaded" and row["ingestion_status"] == "UNSTART":
        reserve(
            s.model_copy(update={"call_reserve_usd": max(s.call_reserve_usd, Decimal("0.020"))})
        )
        await conn.execute(update(jobs).where(job).values(stage="parsing"))
        await conn.commit()
        await api(c, "POST", f"{BASE}/{ds}/chunks", json={"document_ids": [doc]})
    elif (
        state not in ("parsing", "indexed_review", "verified")
        or row["ingestion_status"] == "UNSTART"
    ):
        raise ValueError("reconcile_parse")
    if await poll(c, ds, names, review.name, doc) != 1:
        raise ValueError("unexpected_chunk_count")
    data = await api(c, "GET", f"{BASE}/{ds}/documents/{doc}/chunks", params={"page_size": 2})
    [part] = data["chunks"]
    if (
        data["total"] != 1
        or not part["available"]
        or (part["dataset_id"], part["document_id"], part["docnm_kwd"], part["content"])
        != (ds, doc, review.name, review.excerpt)
    ):
        raise ValueError("extract_mismatch")
    chunks = {identifier(part["id"]): digest(review.excerpt)}
    if state in ("verified", "indexed_review"):
        if not prior or prior.chunk_pin != digest(chunks):
            raise ValueError("stale_chunks")
    else:
        await conn.execute(
            update(provisions).where(provisions.c.job_key == key).values(chunk_pin=digest(chunks))
        )
        await conn.execute(update(jobs).where(job).values(stage="indexed_review"))
        await conn.commit()
    return CheckedFile(
        record=d.record_id,
        version_id=original.version_id,
        dataset_id=ds,
        document_id=doc,
        name=review.name,
        anchors=True,
        chunks=chunks,
        law=review,
    )


async def run(review: Provision, approval_pin: str | None) -> None:
    s = Settings()
    corpus = validate(s.dataset_root)
    d = next(x for x in corpus.documents if x.record_id == review.record)
    validate_review(Path(".bootstrap/context/legal-review"), d, review, s)
    if approval_pin is None:
        print("DRY_RUN", review.key)
        return
    pin = s.approved_kb_sha256
    if approval_pin != review.key or not s.live_enabled or not s.ragflow_api_key or not pin:
        raise ValueError("approval_required")
    folder = Path("artifacts/local/kb")
    base = Release.model_validate_json((folder / (pin + ".json")).read_bytes())
    base.check(corpus, pin, s.policy_as_of)
    engine = engine_for(s)
    try:
        async with (
            engine.connect() as conn,
            httpx.AsyncClient(
                base_url=s.ragflow_base_url,
                headers={"Authorization": "Bearer " + s.ragflow_api_key.get_secret_value()},
                trust_env=False,
                timeout=45,
            ) as client,
        ):
            if not await conn.scalar(text("select pg_try_advisory_lock(6202601)")):
                raise ValueError("import_in_progress")
            try:
                f = await stage(
                    conn,
                    client,
                    s,
                    d,
                    review,
                    {filename(x) for x in corpus.documents if x.bucket == d.bucket},
                )
                candidate = base.model_copy(
                    update={"files": [x for x in base.files if x.record != f.record] + [f]}
                )
                candidate.check(corpus, candidate.fingerprint, s.policy_as_of)
                save_receipt(folder / (candidate.fingerprint + ".json"), candidate)
                print("REVIEW_REQUIRED", candidate.fingerprint)
            finally:
                await conn.rollback()
                await conn.execute(text("select pg_advisory_unlock(6202601)"))
    finally:
        await engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("review", type=Path)
    parser.add_argument("--approved-stage-sha256")
    args = parser.parse_args()
    try:
        asyncio.run(
            run(Provision.model_validate_json(args.review.read_bytes()), args.approved_stage_sha256)
        )
    except Exception as exc:
        print("BLOCKED", type(exc).__name__)
        raise SystemExit(2) from None
