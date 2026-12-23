"""Minh An v2 staging. Default dry-run. Upload does not enqueue parsing."""

import argparse
import asyncio
import hashlib
import json
import re
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import httpx
from pydantic import SecretStr
from sqlalchemy import insert, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncConnection

from minhan.config import RAGFLOW_TAG, Settings
from minhan.db import engine_for, mappings, provisions, versions
from minhan.db import ingestion_jobs as jobs
from minhan.domain import GROUPS
from minhan.kb import (
    EMBEDDING,
    PARSER,
    PILOT,
    PROFILE,
    acl_hash,
    check_anchors,
    check_legal_anchors,
    digest,
    job_key,
    passages,
    source,
)
from minhan.manifest import ValidatedDocument, validate
from minhan.ragflow import check_envelope, document_pages, read_json
from minhan.release import CheckedFile, Release, eligible, publish
from minhan.reserve import reserve
from scripts.app_db import APP, local_dsn
from scripts.seed_personas import seed

BASE = "/api/v1/datasets"


def identifier(value: object) -> str:
    if not isinstance(value, str) or not re.fullmatch("[a-zA-Z0-9_-]{1,128}", value):
        raise ValueError("invalid_remote_id")
    return value


async def api(c: httpx.AsyncClient, method: str, path: str, **kwargs: Any) -> Any:
    for attempt in range(2):
        try:
            async with c.stream(method, path, **kwargs) as response:
                if method == "GET" and not attempt and response.status_code in (502, 503, 504):
                    continue
                obj = await read_json(response, 4_000_000)
                check_envelope(obj)
                return obj.get("data")
        except (httpx.TimeoutException, httpx.NetworkError):
            if method != "GET" or attempt:
                raise
    raise ValueError("read_failed")


async def bucket(c: httpx.AsyncClient, group: str) -> str:
    if group not in GROUPS:
        raise ValueError("invalid_group")
    name = f"minhan-v2-{group.lower()}-{PROFILE[:10]}"
    for attempt in range(2):
        values = await api(c, "GET", BASE, params={"name": name, "page_size": 10})
        if values:
            [row] = values
            conf = row["parser_config"]
            if (
                row["name"] != name
                or row["permission"] != "me"
                or row["embedding_model"] != EMBEDDING
                or row["parser_id"] != "general"
                or row["language"] != "Vietnamese"
                or any(
                    any(conf[k].get(f) != v for f, v in fields.items())
                    for k, fields in PARSER["parser_config"].items()
                )
            ):
                raise ValueError("profile_conflict")
            return identifier(row["id"])
        if not attempt:
            await api(
                c,
                "POST",
                BASE,
                json={"name": name, "embedding_model": EMBEDDING, "permission": "me", **PARSER},
            )
    raise ValueError("dataset_not_visible")


def filename(d: ValidatedDocument) -> str:
    return f"{d.doc_id}-v{d.version}-{d.sha256[:16]}{d.source.suffix}"


def inventory_name(d: ValidatedDocument) -> str:
    """A quarantined scan remains physically present, never a new search target."""
    if d.archived_sha256:
        return f"{d.doc_id}-v{d.version}-{d.archived_sha256[:16]}{d.registry_source.suffix}"
    return filename(d)


async def inventory(c: httpx.AsyncClient, ds: str, names: set[str]) -> dict[str, Any]:
    async def fetch(page: int) -> dict[str, Any]:
        data: dict[str, Any] = await api(
            c, "GET", f"{BASE}/{identifier(ds)}/documents", params={"page_size": 50, "page": page}
        )
        return data

    docs = await document_pages(fetch)
    if len({r["name"] for r in docs}) != len(docs) or any(
        r["name"] not in names or r["dataset_id"] != ds for r in docs
    ):
        raise ValueError("foreign_or_duplicate_document")
    return {r["name"]: r for r in docs}


async def upload(
    c: httpx.AsyncClient,
    ds: str,
    names: set[str],
    d: ValidatedDocument,
    blob: bytes,
    known: str | None,
    *,
    derivative: str | None = None,
) -> dict[str, Any]:
    path = f"{BASE}/{ds}/documents"
    if d.archived_sha256 and not derivative:
        raise ValueError("provision_only")
    name = derivative or filename(d)
    docs = await inventory(c, ds, names)
    if name not in docs:
        if known:
            raise ValueError("mapped_file_missing")
        try:
            await api(c, "POST", path, files={"file": (name, blob)})
        except (httpx.TimeoutException, httpx.NetworkError):
            pass  # read back an uncertain upload, never blindly POST again
        docs = await inventory(c, ds, names)
    row: dict[str, Any] = docs[name]
    doc = identifier(row["id"])
    if known and doc != known:
        raise ValueError("identity_changed")
    response = await c.get(f"{path}/{doc}")
    if response.status_code != 200 or hashlib.sha256(response.content).hexdigest() != d.sha256:
        raise ValueError("remote_checksum_mismatch")
    return row


async def stage(conn: AsyncConnection, d: ValidatedDocument, v: UUID, ds: str, doc: str) -> None:
    await conn.execute(
        insert(mappings).values(
            version_id=v,
            dataset_id=ds,
            document_id=doc,
            bucket=d.bucket,
            source_name=filename(d),
            active=False,
        )
    )
    # Keep immutable catalog fields unchanged. The job key pins both component profiles.
    await conn.execute(
        update(jobs).where(jobs.c.idempotency_key == job_key(d)).values(stage="uploaded")
    )


async def poll(c: httpx.AsyncClient, ds: str, names: set[str], name: str, doc: str) -> int:
    async with asyncio.timeout(180):
        for _ in range(60):
            r = (await inventory(c, ds, names))[name]
            if r["id"] != doc or r["ingestion_status"] in ("FAILED", "CANCELLED"):
                raise ValueError("parse_failed")
            if r["ingestion_status"] == "COMPLETED" and r["chunk_count"] > 0:
                return int(r["chunk_count"])
            await asyncio.sleep(3)
    raise TimeoutError


async def quality(
    c: httpx.AsyncClient, ds: str, doc: str, d: ValidatedDocument, blob: bytes, count: int
) -> dict[str, str]:
    chunks: list[dict[str, Any]] = []
    for page in range(1, (count + 99) // 100 + 1):
        data = await api(
            c, "GET", f"{BASE}/{ds}/documents/{doc}/chunks", params={"page": page, "page_size": 100}
        )
        if data["total"] != count:
            raise ValueError("chunk_count_changed")
        chunks.extend(data["chunks"])
    if (
        not chunks
        or len(chunks) != count
        or any(
            r["dataset_id"] != ds
            or r["document_id"] != doc
            or r["docnm_kwd"] != filename(d)
            or not r["available"]
            or not r["content"].strip()
            for r in chunks
        )
    ):
        raise ValueError("chunk_provenance")
    hashes = {identifier(r["id"]): digest(r["content"]) for r in chunks}
    if len(hashes) != count:
        raise ValueError("duplicate_chunk")
    if d.bucket == "G-LOCK":
        return hashes
    lines = passages(blob, d.source.suffix)
    if d.kind == "PUBLIC_LAW":
        check_legal_anchors(lines, (r["content"] for r in chunks))
    elif not check_anchors(lines, (r["content"] for r in chunks)):
        raise ValueError("anchor_failure")
    return hashes


async def run(settings: Settings, mode: str) -> None:
    corpus = validate(settings.dataset_root)
    print(
        json.dumps(
            dict(
                mode=mode,
                manifest=corpus.input_sha256,
                acl=acl_hash(corpus),
                profile=PROFILE,
                planned=len(corpus.documents),
                pilot=len(PILOT),
            )
        )
    )
    if mode == "dry-run":
        return
    if (
        not settings.ragflow_api_key
        or settings.expected_ragflow_tag != RAGFLOW_TAG
        or settings.embedding_model != EMBEDDING.split("@")[0]
    ):
        raise ValueError("unexpected_profile")
    if mode.startswith("parse") and (
        not settings.live_enabled
        or not settings.budget_run_id
        or not 0 < settings.call_reserve_usd <= settings.hard_budget_usd
    ):
        raise ValueError("budget_required")
    engine = engine_for(settings)
    try:
        if mode != "withdraw":
            await seed(engine, corpus, settings.policy_as_of)
        if mode in ("publish", "withdraw"):
            pin = settings.approved_kb_sha256
            if not pin:
                raise ValueError("approval_required")
            receipt = Release.model_validate_json(
                Path("artifacts/local/kb", pin + ".json").read_bytes()
            )
            if mode == "publish" and receipt.laws:
                from scripts.stage_law import validate_review

                docs = {d.record_id: d for d in corpus.documents}
                for record, group in receipt.laws.items():
                    for law in group:
                        validate_review(
                            Path(".bootstrap/context/legal-review"), docs[record], law, settings
                        )
            async with engine.begin() as tx:
                await publish(
                    tx, corpus, receipt, pin, settings.policy_as_of, withdraw=mode == "withdraw"
                )
            return
        async with (
            httpx.AsyncClient(
                base_url=settings.ragflow_base_url,
                headers={"Authorization": "Bearer " + settings.ragflow_api_key.get_secret_value()},
                timeout=90,
                trust_env=False,
            ) as c,
            engine.connect() as conn,
        ):
            # One importer across processes. Session lock survives per-file commits.
            if not await conn.scalar(text("select pg_try_advisory_lock(6202601)")):
                raise ValueError("import_in_progress")
            try:
                ids = {g: await bucket(c, g) for g in GROUPS}
                if len(set(ids.values())) != len(GROUPS):
                    raise ValueError("duplicate_dataset")
                print("buckets", len(ids), "hash", digest(ids))
                by_key = {
                    r.logical_id + "@" + r.version_label: r.version_id
                    for r in await conn.execute(select(versions))
                }
                for d in corpus.documents:
                    await conn.execute(
                        pg_insert(jobs)
                        .values(
                            job_id=uuid4(),
                            version_id=by_key[d.record_id],
                            idempotency_key=job_key(d),
                            stage="planned",
                            started_at=datetime.now(UTC),
                        )
                        .on_conflict_do_nothing(index_elements=["idempotency_key"])
                    )
                await conn.commit()
                checks: list[CheckedFile] = []
                ordered = sorted(corpus.documents, key=lambda d: d.record_id not in PILOT)
                for d in ordered:
                    if d.archived_sha256:
                        print(d.record_id, "provision_only")
                        continue
                    if d.record_id not in PILOT:
                        if mode not in ("parse-all", "parse-queue", "collect"):
                            continue
                        pilot = Release(
                            manifest=corpus.input_sha256,
                            profile=PROFILE,
                            acl=acl_hash(corpus),
                            files=checks[: len(PILOT)],
                        )
                        if (
                            len(pilot.files) != len(PILOT)
                            or pilot.fingerprint != settings.approved_pilot_sha256
                        ):
                            raise ValueError("pilot_approval_required")
                    v = by_key[d.record_id]
                    ds = ids[d.bucket]
                    names = {inventory_name(x) for x in corpus.documents if x.bucket == d.bucket}
                    names.update(
                        (
                            await conn.execute(
                                select(provisions.c.source_name).where(
                                    provisions.c.dataset_id == ds
                                )
                            )
                        ).scalars()
                    )
                    blob = source(settings.dataset_root, d)
                    prior = (
                        await conn.execute(select(mappings).where(mappings.c.version_id == v))
                    ).one_or_none()
                    if prior and (prior.dataset_id, prior.bucket, prior.source_name) != (
                        ds,
                        d.bucket,
                        filename(d),
                    ):
                        raise ValueError("mapping_conflict")
                    if mode == "collect":
                        row = (await inventory(c, ds, names))[filename(d)]
                        if not prior or prior.document_id != row["id"]:
                            raise ValueError("mapping_conflict")
                    else:
                        row = await upload(
                            c, ds, names, d, blob, prior.document_id if prior else None
                        )
                    tags = {"logical_id": d.doc_id, "version_id": str(v)}
                    if not row.get("meta_fields") and row["ingestion_status"] == "UNSTART":
                        await api(
                            c,
                            "PATCH",
                            f"{BASE}/{ds}/documents/{identifier(row['id'])}",
                            json={"meta_fields": tags},
                        )
                        fresh = (await inventory(c, ds, names))[filename(d)]
                        if fresh["id"] != row["id"]:
                            raise ValueError("mapping_conflict")
                        row = fresh
                    if row.get("meta_fields") != tags:
                        raise ValueError("metadata_conflict")
                    if not prior:
                        await stage(conn, d, v, ds, row["id"])
                    await conn.commit()
                    print(
                        d.record_id,
                        "local SHA" if mode == "collect" else "checksum PASS",
                        row["ingestion_status"],
                        row["chunk_count"],
                    )
                    if mode == "pilot":
                        continue
                    state = await conn.scalar(
                        select(jobs.c.stage).where(jobs.c.idempotency_key == job_key(d))
                    )
                    if (
                        state in ("quarantined", "indexed_review")
                        and row["ingestion_status"] == "COMPLETED"
                    ):
                        state = "parsing"
                    if state in ("quarantined", "failed"):
                        if d.record_id in PILOT:
                            raise ValueError("review_required")
                        print(d.record_id, "review_required")
                        continue
                    if mode == "collect" and row["ingestion_status"] not in (
                        "FAILED",
                        "CANCELLED",
                        "COMPLETED",
                    ):
                        print(d.record_id, "PENDING")
                        continue
                    if row["ingestion_status"] == "UNSTART" and state == "uploaded":
                        reserve(
                            settings.model_copy(
                                update={
                                    "call_reserve_usd": max(
                                        settings.call_reserve_usd,
                                        Decimal("0.020")
                                        if d.kind == "PUBLIC_LAW"
                                        else Decimal("0.004"),
                                    )
                                }
                            )
                        )
                        await conn.execute(
                            update(jobs)
                            .where(jobs.c.idempotency_key == job_key(d))
                            .values(stage="parsing")
                        )
                        await conn.commit()
                        await api(
                            c, "POST", f"{BASE}/{ds}/chunks", json={"document_ids": [row["id"]]}
                        )
                    elif state not in ("parsing", "verified", "indexed_locked"):
                        raise ValueError("unexpected_parse")
                    if mode == "parse-queue" and d.record_id not in PILOT:
                        continue
                    try:
                        count = await poll(c, ds, names, filename(d), row["id"])
                        hashes = await quality(c, ds, row["id"], d, blob, count)
                    except TimeoutError:
                        print(d.record_id, "poll_timeout")
                        if d.record_id in PILOT:
                            raise
                        continue
                    except ValueError as exc:
                        reason = str(exc) if re.fullmatch("[a-z_]+", str(exc)) else "quality_failed"
                        await conn.execute(
                            update(jobs)
                            .where(jobs.c.idempotency_key == job_key(d))
                            .values(stage="quarantined", error_code=reason)
                        )
                        await conn.commit()
                        print(d.record_id, "quarantined", reason)
                        if d.record_id in PILOT:
                            raise
                        continue
                    if not eligible(d):
                        locked = d.bucket == "G-LOCK"
                        label = "indexed_locked" if locked else "indexed_review"
                        await conn.execute(
                            update(jobs)
                            .where(jobs.c.idempotency_key == job_key(d))
                            .values(stage=label, error_code=None if locked else "provision_review")
                        )
                        await conn.commit()
                        print(d.record_id, label, count, digest(hashes))
                        continue
                    if state == "parsing":
                        await conn.execute(
                            update(jobs)
                            .where(jobs.c.idempotency_key == job_key(d))
                            .values(stage="parsing", error_code=None)
                        )
                        await conn.commit()
                    checks.append(
                        CheckedFile(
                            record=d.record_id,
                            version_id=v,
                            dataset_id=ds,
                            document_id=row["id"],
                            name=filename(d),
                            chunks=hashes,
                            anchors=True,
                        )
                    )
                if checks:
                    receipt = Release(
                        manifest=corpus.input_sha256,
                        profile=PROFILE,
                        acl=acl_hash(corpus),
                        files=checks,
                    )
                    path = Path("artifacts/local/kb", receipt.fingerprint + ".json")
                    path.parent.mkdir(parents=True, exist_ok=True)
                    await asyncio.to_thread(save_receipt, path, receipt)
                    print("REVIEW_REQUIRED", receipt.fingerprint)
            finally:
                await conn.rollback()
                await conn.execute(text("select pg_advisory_unlock(6202601)"))
    finally:
        await engine.dispose()


def save_receipt(path: Path, receipt: Release) -> None:
    if not path.exists():
        with path.open("x", encoding="utf8") as out:
            out.write(receipt.model_dump_json())


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "mode",
        nargs="?",
        default="dry-run",
        choices=[
            "dry-run",
            "pilot",
            "parse-pilot",
            "parse-all",
            "parse-queue",
            "collect",
            "publish",
            "withdraw",
        ],
    )
    p.add_argument(
        "--app-db", action="store_true", help="Use existing local app Compose credentials"
    )
    args = p.parse_args()
    try:
        settings = (
            Settings(database_url=SecretStr(local_dsn(APP)))
            if args.app_db and args.mode != "dry-run"
            else Settings()
        )
        asyncio.run(run(settings, args.mode))
    except Exception as e:
        reason = (
            str(e)
            if type(e) is ValueError and re.fullmatch("[a-z_]+", str(e))
            else type(e).__name__
        )
        print("BLOCKED", reason)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
