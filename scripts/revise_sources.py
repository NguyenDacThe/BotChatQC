"""Prepare a reversible source-only revision. Never parse or activate a law PDF."""

import argparse
import asyncio
from dataclasses import replace
from datetime import UTC, date, datetime
from pathlib import Path
from uuid import uuid4

from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncConnection

from minhan.config import Settings
from minhan.db import engine_for, mappings, policy, provisions, versions
from minhan.db import ingestion_jobs as jobs
from minhan.kb import job_key
from minhan.manifest import ValidatedCorpus, validate
from minhan.release import Release, publish
from scripts.ingest import inventory_name, save_receipt


def candidate(
    old: ValidatedCorpus, new: ValidatedCorpus, base: Release, pin: str, day: date
) -> Release:
    base.check(old, pin, day)
    if (
        base.laws
        or len(old.documents) != len(new.documents)
        or old.registry_pin != new.registry_pin
    ):
        raise ValueError("internal_base_required")
    changed = False
    for a, b in zip(old.documents, new.documents, strict=True):
        if a == b:
            continue
        if (
            a.kind != "PUBLIC_LAW"
            or a.sha256 == b.sha256
            or a.registry_source != b.registry_source
            or replace(a, sha256=b.sha256, archived_sha256=b.archived_sha256, source=b.source) != b
            or inventory_name(a) != inventory_name(b)
            or not (
                (a.archived_sha256 is None and b.archived_sha256 == a.sha256)
                or (b.archived_sha256 is None and a.archived_sha256 == b.sha256)
            )
        ):
            raise ValueError("invalid_source_delta")
        changed = True
    if not changed or old.input_sha256 == new.input_sha256:
        raise ValueError("empty_delta")
    result = base.model_copy(update={"manifest": new.input_sha256})
    result.check(new, result.fingerprint, day)
    return result


async def transition(
    conn: AsyncConnection,
    old: ValidatedCorpus,
    new: ValidatedCorpus,
    base: Release,
    pin: str,
    approved: str,
    day: date,
) -> None:
    target = candidate(old, new, base, pin, day)
    if not conn.in_transaction() or approved != target.fingerprint:
        raise ValueError("approval_required")
    async with conn.begin_nested():
        if not await conn.scalar(text("select pg_try_advisory_xact_lock(6202601)")):
            raise ValueError("import_in_progress")
        state = (await conn.execute(select(policy).with_for_update())).one()
        if state.corpus_version not in (old.input_sha256, new.input_sha256) or await conn.scalar(
            select(provisions.c.job_key).where(provisions.c.release_pin.is_not(None)).limit(1)
        ):
            raise ValueError("stale_policy")
        before = new if state.corpus_version == new.input_sha256 else old
        records = {
            (r.logical_id, r.version_label): r
            for r in await conn.execute(select(versions).with_for_update())
        }
        if len(records) != len(before.documents):
            raise ValueError("stale_catalog")
        for a, b in zip(before.documents, new.documents, strict=True):
            r = records[a.doc_id, a.version]
            if (r.sha256, r.config_fingerprint, r.source_relative_path) != (
                a.registry_sha256,
                before.registry_pin,
                a.registry_source.as_posix(),
            ):
                raise ValueError("stale_source")
            if a != b or b.archived_sha256:
                mapping = (
                    await conn.execute(
                        select(mappings)
                        .where(mappings.c.version_id == r.version_id)
                        .with_for_update()
                    )
                ).one()
                if (
                    r.active
                    or mapping.active
                    or mapping.bucket != b.bucket
                    or mapping.source_name != inventory_name(b)
                ):
                    raise ValueError("unsafe_mapping")
                for d in (a, b):
                    job = await conn.scalar(
                        select(jobs.c.stage)
                        .where(
                            jobs.c.idempotency_key == job_key(d), jobs.c.version_id == r.version_id
                        )
                        .with_for_update()
                    )
                    if job is None and d != a and d.archived_sha256:
                        await conn.execute(
                            jobs.insert().values(
                                job_id=uuid4(),
                                version_id=r.version_id,
                                idempotency_key=job_key(d),
                                stage="quarantined",
                                error_code="provision_only",
                                started_at=datetime.now(UTC),
                            )
                        )
                    elif job != "quarantined" and not (
                        job == "indexed_review" and not d.archived_sha256
                    ):
                        raise ValueError("unsafe_job")
        if before is old:
            await conn.execute(
                update(policy)
                .where(policy.c.singleton == 1)
                .values(corpus_version=new.input_sha256)
            )
        await publish(conn, new, target, approved, day)


async def run(root: Path, approved: str | None) -> None:
    s = Settings()
    old, new = validate(s.dataset_root), validate(root)
    pin = s.approved_kb_sha256
    if not pin:
        raise ValueError("base_required")
    folder = Path("artifacts/local/kb")
    base = Release.model_validate_json((folder / (pin + ".json")).read_bytes())
    result = candidate(old, new, base, pin, s.policy_as_of)
    path = folder / (result.fingerprint + ".json")
    save_receipt(path, result)
    if Release.model_validate_json(path.read_bytes()) != result:
        raise ValueError("receipt_conflict")
    if not approved:
        print("REVIEW_REQUIRED", result.fingerprint)
        return
    engine = engine_for(s)
    try:
        async with engine.begin() as conn:
            await transition(conn, old, new, base, pin, approved, s.policy_as_of)
    finally:
        await engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("target_root", type=Path)
    parser.add_argument("--approved-target-sha256")
    args = parser.parse_args()
    asyncio.run(run(args.target_root, args.approved_target_sha256))
