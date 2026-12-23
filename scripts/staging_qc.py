"""Local operator only. Authenticate to the app DB and RAGFlow, never expose a route."""

from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncConnection

from minhan.config import Settings
from minhan.db import acl, ingestion_jobs, mappings, policy, versions
from minhan.domain import AuthorizedScope, Evidence, Mapping, Principal
from minhan.kb import PROFILE, acl_hash, job_key
from minhan.manifest import ValidatedCorpus
from minhan.ragflow import RAGFlowGateway
from minhan.release import Release, eligible
from minhan.reserve import reserve


async def probe(
    conn: AsyncConnection,
    settings: Settings,
    corpus: ValidatedCorpus,
    receipt: Release,
    persona: str,
    question: str,
    historical: bool = False,
) -> tuple[Evidence, ...]:
    state = (await conn.execute(select(policy).with_for_update(read=True))).one()
    if (
        receipt.manifest != state.corpus_version
        or state.corpus_version != corpus.input_sha256
        or state.as_of != settings.policy_as_of
        or receipt.profile != PROFILE
        or receipt.acl != acl_hash(corpus)
    ):
        raise ValueError("stale_receipt")
    docs = {d.record_id: d for d in corpus.documents}
    allowed = []
    for f in receipt.files:
        d = docs[f.record]
        if not eligible(d) or persona not in d.allowed or (d.status == "EXPIRED") != historical:
            continue
        row = (
            await conn.execute(
                select(mappings)
                .select_from(mappings)
                .join(versions, mappings.c.version_id == versions.c.version_id)
                .join(acl, acl.c.logical_id == versions.c.logical_id)
                .join(ingestion_jobs, ingestion_jobs.c.version_id == versions.c.version_id)
                .where(
                    versions.c.logical_id == d.doc_id,
                    versions.c.version_label == d.version,
                    versions.c.sha256 == d.sha256,
                    mappings.c.version_id == f.version_id,
                    mappings.c.bucket == d.bucket,
                    acl.c.persona_id == persona,
                    acl.c.allowed,
                    acl.c.epoch == state.epoch,
                    ingestion_jobs.c.idempotency_key == job_key(d),
                    ingestion_jobs.c.stage.in_(("parsing", "verified")),
                )
                .with_for_update(read=True)
            )
        ).one()
        allowed.append(
            Mapping(
                d.doc_id, f.version_id, row.dataset_id, row.document_id, d.bucket, row.source_name
            )
        )
    scope = AuthorizedScope(Principal(uuid4(), persona), state.epoch, state.as_of, tuple(allowed))
    receipt.check_scope(scope)
    reserve(settings)
    gateway = RAGFlowGateway(
        settings.model_copy(update={"approved_kb_sha256": receipt.fingerprint}), release=receipt
    )
    return await gateway.retrieve(question, scope)


async def run_probe(pin: str, persona: str, question: str, historical: bool) -> None:
    import re
    from pathlib import Path

    from pydantic import SecretStr

    from minhan.db import engine_for
    from minhan.manifest import validate
    from scripts.app_db import APP, local_dsn

    if not re.fullmatch("[a-f0-9]{64}", pin) or not 0 < len(question.strip()) <= 4000:
        raise ValueError("bad_probe")
    settings = Settings(database_url=SecretStr(local_dsn(APP)))
    receipt = Release.model_validate_json(Path("artifacts/local/kb", pin + ".json").read_bytes())
    if pin != receipt.fingerprint:
        raise ValueError("stale_receipt")
    corpus = validate(settings.dataset_root)
    engine = engine_for(settings)
    try:
        async with engine.begin() as conn:
            result = await probe(conn, settings, corpus, receipt, persona, question, historical)
            print([e.mapping.logical_id for e in result])
    finally:
        await engine.dispose()


if __name__ == "__main__":
    import argparse
    import asyncio
    import getpass

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pin")
    parser.add_argument("persona")
    parser.add_argument("--historical", action="store_true")
    args = parser.parse_args()
    try:
        asyncio.run(run_probe(args.pin, args.persona, getpass.getpass("Query: "), args.historical))
    except Exception:
        raise SystemExit("QC probe failed") from None
