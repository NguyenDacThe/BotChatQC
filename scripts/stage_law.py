"""Stage a reviewed delta, or remove one from a candidate. No publication here."""

import argparse
import asyncio
import hashlib
import io
import json
import re
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path, PurePosixPath
from typing import Any
from uuid import uuid4

import httpx
from pypdf import PdfReader
from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncConnection

from minhan.config import Settings
from minhan.db import engine_for, mappings, policy, provisions, versions
from minhan.db import ingestion_jobs as jobs
from minhan.kb import digest, job_key, legal_page, source
from minhan.law_word import read_pages, review_pages
from minhan.live import ATTACK
from minhan.manifest import ValidatedDocument, safe_path, validate
from minhan.release import CheckedFile, Provision, Release
from minhan.reserve import reserve
from scripts.ingest import (
    BASE,
    api,
    identifier,
    inventory,
    inventory_name,
    poll,
    save_receipt,
    upload,
)


def validate_review(root: Path, d: ValidatedDocument, review: Provision, s: Settings) -> None:
    if not review.covers(d, s.policy_as_of) or ATTACK.search(" ".join(review.excerpt.split())):
        raise ValueError("invalid_review")
    last = review.last_page or review.page
    if d.source.suffix == ".docx":
        if review.ocr_sha256:
            raise ValueError("unexpected_ocr")
        if review.embedding_origin:
            prior = safe_path(root, PurePosixPath(review.embedding_origin)).read_bytes()
            if hashlib.sha256(prior).hexdigest() != review.embedding_origin or read_pages(
                prior
            ) != read_pages(source(s.dataset_root, d)):
                raise ValueError("embedding_origin_mismatch")
        number, pages = review_pages(s.dataset_root, d, review.page, last)
        # Include only the pinned catalog title to disambiguate similar clauses
        # in retrieval. The rest must match the PDF-backed page text exactly.
        prefix = f"{d.title} ({number}) — "
        if not review.excerpt.startswith(prefix):
            raise ValueError("law_title")
        validate_pages(review.model_copy(update={"excerpt": review.excerpt[len(prefix) :]}), pages)
    else:
        validate_pdf(root, d, review, s, last)
    validate_evidence(root, review)


def validate_pdf(
    root: Path, d: ValidatedDocument, review: Provision, s: Settings, last: int
) -> None:
    pdf = PdfReader(io.BytesIO(source(s.dataset_root, d)))
    if last > len(pdf.pages):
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
        pages = [p["text"] for p in bundle["pages"][review.page - 1 : last]]
    else:
        pages = [legal_page(pdf.pages[i].extract_text()) for i in range(review.page - 1, last)]
    validate_pages(review, pages)


def validate_evidence(root: Path, review: Provision) -> None:
    for pin in (
        review.approval,
        review.page_review,
        review.transition_review,
        review.amendment_review,
    ):
        blob = safe_path(root, PurePosixPath(pin)).read_bytes()
        if not blob or hashlib.sha256(blob).hexdigest() != pin:
            raise ValueError("missing_review_evidence")
        if pin == review.approval:
            # The trusted operator pins a decision covering this exact text, date,
            # locator, page checks and applicability evidence, not just a nonempty file.
            decision = json.loads(blob)
            if (
                decision.get("decision") != "approved"
                or decision.get("scope") != review.review_scope
            ):
                raise ValueError("unbound_approval")


def validate_pages(review: Provision, pages: list[str]) -> None:
    normalized = [" ".join(t.split()) for t in pages]
    text = " ".join(normalized)
    excerpt = " ".join(review.excerpt.split())
    start = text.find(excerpt)
    if (
        len(pages) != (review.last_page or review.page) - review.page + 1
        or not all(normalized)
        or start < 0
        or text.count(excerpt) != 1
        or start >= len(normalized[0])
        or start + len(excerpt) <= len(text) - len(normalized[-1])
    ):
        raise ValueError("page_mismatch")
    # Do not cross into a second article within a single approved unit.
    headings = list(re.finditer(r"(?:^|\s)(Điều [0-9]+[a-z]?)\.(?=\s)", excerpt))
    article, *parts = review.article.split(", ")
    preceding = re.findall(r"(?:^|\s)(Điều [0-9]+[a-z]?)\.(?=\s)", text[:start])
    if (
        len(headings) > 1
        or (headings and headings[0][1] != article)
        or (not headings and preceding and preceding[-1] != article)
    ):
        raise ValueError("article_mismatch")
    if parts == ["khoản 1 và 2"]:
        markers = re.findall(r"(?<!Điều )(?<!năm )\b([1-9][0-9]*)\.\s", excerpt)
        if markers != ["1", "2"]:
            raise ValueError("paragraph_mismatch")
    elif parts:
        paragraph = parts[0].split()[-1]
        marker = re.search(r"(?<!Điều )\b([1-9][0-9]*)\.\s", excerpt)
        if len(parts) == 1 and (not marker or marker[1] != paragraph):
            raise ValueError("paragraph_mismatch")
        if len(parts) == 2:
            point = parts[1].split()[-1]
            before = re.findall(r"(?<!Điều )\b([1-9][0-9]*)\.\s", text[:start])
            if not excerpt.startswith(point + ") ") or (before and before[-1] != paragraph):
                raise ValueError("point_mismatch")


def pin_parts(
    review: Provision, ds: str, doc: str, parts: list[dict[str, Any]]
) -> tuple[dict[str, str], dict[str, tuple[int, int]] | None]:
    """Match every returned piece once, with no omitted condition or overlapping text."""
    if not 1 <= len(parts) <= 32:
        raise ValueError("unexpected_chunk_count")
    chunks = {}
    spans = {}
    for part in parts:
        key = identifier(part["id"])
        t = part["content"]
        if (
            not part["available"]
            or (part["dataset_id"], part["document_id"], part["docnm_kwd"])
            != (ds, doc, review.name)
            or key in chunks
            or not isinstance(t, str)
            or not t.strip()
            or review.excerpt.count(t) != 1
        ):
            raise ValueError("extract_mismatch")
        offset = review.excerpt.index(t)
        spans[key] = (offset, offset + len(t))
        chunks[key] = digest(t)
    if len(chunks) == 1 and list(chunks.values()) == [digest(review.excerpt)]:
        return chunks, None
    return chunks, spans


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
                versions.c.sha256 == d.registry_sha256,
                mappings.c.bucket == d.bucket,
                mappings.c.source_name == inventory_name(d),
                ~mappings.c.active,
                ~versions.c.active,
            )
        )
    ).one()
    ds = identifier(original.dataset_id)
    if d.archived_sha256 and not await conn.scalar(
        select(jobs.c.job_id).where(
            jobs.c.version_id == original.version_id,
            jobs.c.idempotency_key == job_key(d),
            jobs.c.stage == "quarantined",
            jobs.c.error_code == "provision_only",
        )
    ):
        raise ValueError("missing_revision")
    names.update(
        (
            await conn.execute(
                select(provisions.c.source_name).where(provisions.c.dataset_id == ds)
            )
        ).scalars()
    )
    names.add(review.name)
    key = review.content_key
    prior = (
        await conn.execute(select(provisions).where(provisions.c.job_key == key))
    ).one_or_none()
    if review.embedding_origin and (not prior or not prior.chunk_pin):
        raise ValueError("missing_prior_embedding")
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
    count = await poll(c, ds, names, review.name, doc)
    data = await api(c, "GET", f"{BASE}/{ds}/documents/{doc}/chunks", params={"page_size": 32})
    if count != data["total"] or count != len(data["chunks"]):
        raise ValueError("unexpected_chunk_count")
    chunks, spans = pin_parts(review, ds, doc, data["chunks"])
    checked = CheckedFile(
        record=d.record_id,
        version_id=original.version_id,
        dataset_id=ds,
        document_id=doc,
        name=review.name,
        anchors=True,
        chunks=chunks,
        law=review,
        spans=spans,
    )
    if not checked.complete():
        raise ValueError("incomplete_extract")
    if state in ("verified", "indexed_review"):
        if not prior or prior.chunk_pin != checked.chunk_pin:
            raise ValueError("stale_chunks")
    else:
        await conn.execute(
            update(provisions)
            .where(provisions.c.job_key == key)
            .values(chunk_pin=checked.chunk_pin)
        )
        await conn.execute(update(jobs).where(job).values(stage="indexed_review"))
        await conn.commit()
    return checked


async def run(
    review: Provision | None,
    approval_pin: str | None,
    candidate_pin: str | None = None,
    remove: str | None = None,
) -> None:
    s = Settings()
    corpus = validate(s.dataset_root)
    folder = Path("artifacts/local/kb")
    pin = candidate_pin or s.approved_kb_sha256
    if review:
        d = next(x for x in corpus.documents if x.record_id == review.record)
        validate_review(Path(".bootstrap/context/legal-review"), d, review, s)
        if approval_pin is None:
            print("DRY_RUN", review.key)
            return
    if not pin or not re.fullmatch("[a-f0-9]{64}", pin):
        raise ValueError("base_required")
    base = Release.model_validate_json((folder / (pin + ".json")).read_bytes())
    base.check(corpus, pin, s.policy_as_of)
    if not review:
        candidate = base.revise(None, remove=remove)
        candidate.check(corpus, candidate.fingerprint, s.policy_as_of)
        save_receipt(folder / (candidate.fingerprint + ".json"), candidate)
        print("REVIEW_REQUIRED", candidate.fingerprint)
        return
    if approval_pin != review.key or not s.live_enabled or not s.ragflow_api_key:
        raise ValueError("approval_required")
    for other in base.laws.get(review.record, ()):
        if other.article != review.article and other.conflicts(review):
            raise ValueError("overlapping_provisions")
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
                if await conn.scalar(select(policy.c.corpus_version)) != corpus.input_sha256:
                    raise ValueError("stale_policy")
                f = await stage(
                    conn,
                    client,
                    s,
                    d,
                    review,
                    {inventory_name(x) for x in corpus.documents if x.bucket == d.bucket},
                )
                candidate = base.revise(f)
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
    parser.add_argument("review", type=Path, nargs="?")
    parser.add_argument("--remove-review-key")
    parser.add_argument("--candidate-sha256")
    parser.add_argument("--approved-stage-sha256")
    args = parser.parse_args()
    if bool(args.review) == bool(args.remove_review_key):
        parser.error("choose a reviewed extract or a removal")
    try:
        asyncio.run(
            run(
                Provision.model_validate_json(args.review.read_bytes()) if args.review else None,
                args.approved_stage_sha256,
                args.candidate_sha256,
                args.remove_review_key,
            )
        )
    except Exception as exc:
        print("BLOCKED", type(exc).__name__)
        raise SystemExit(2) from None
