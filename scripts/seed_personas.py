import argparse
import asyncio
import json
import secrets
import sys
from datetime import date, timedelta
from pathlib import Path
from uuid import uuid4

from pydantic import ValidationError
from sqlalchemy import insert, select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine

from minhan.config import Settings
from minhan.db import (
    acl,
    documents,
    engine_for,
    personas,
    policy,
    revision_matches,
    users,
    versions,
)
from minhan.domain import BUCKETS, PERSONAS
from minhan.manifest import ManifestError, ValidatedCorpus, validate
from minhan.security import hash_password

Catalog = dict[str, tuple[str, str, str, str | None, str]]
Records = dict[tuple[str, str], tuple[str, str, str, date | None, date | None, str]]
Decisions = dict[tuple[str, str], tuple[bool, int]]


def plan_seed(corpus: ValidatedCorpus) -> tuple[Catalog, Records, Decisions]:
    catalog = {
        doc.doc_id: (doc.department, doc.kind, doc.title, doc.source_url, doc.bucket)
        for doc in corpus.documents
    }
    if any(
        d.bucket not in BUCKETS
        or d.allowed != BUCKETS[d.bucket]
        or catalog[d.doc_id] != (d.department, d.kind, d.title, d.source_url, d.bucket)
        for d in corpus.documents
    ):
        raise ValueError("inconsistent_catalog")
    # Excel end dates include the final calendar day. SQL uses [from,to).
    records = {
        (d.doc_id, d.version): (
            d.registry_sha256,
            d.registry_source.as_posix(),
            corpus.registry_pin,
            d.effective_from,
            d.effective_to + timedelta(days=1) if d.effective_to else None,
            d.status,
        )
        for d in corpus.documents
    }
    if len(records) != len(corpus.documents):
        raise ValueError("duplicate_version")
    decisions = {
        (doc.doc_id, persona): (persona in doc.allowed, 1)
        for doc in corpus.documents
        for persona in PERSONAS
    }
    return catalog, records, decisions


async def seed(
    engine: AsyncEngine,
    corpus: ValidatedCorpus,
    as_of: date,
    accounts: tuple[tuple[str, str, str], ...] = (),
) -> None:
    if not await revision_matches(engine):
        raise ValueError("migration_required")
    catalog, records, decisions = plan_seed(corpus)
    async with engine.begin() as conn:
        # Serialize import and account creation inside the isolated app DB.
        await conn.execute(text("LOCK TABLE policy_state IN EXCLUSIVE MODE"))
        state = (await conn.execute(select(policy))).mappings().one_or_none()
        if state is None:
            if corpus.registry_pin != corpus.input_sha256:
                raise ValueError("original_registry_required")
            await conn.execute(
                insert(personas),
                [
                    {"persona_id": name, "department": dept, "level": level, "active": True}
                    for name, (dept, level) in PERSONAS.items()
                ],
            )
            await conn.execute(
                insert(documents),
                [
                    dict(
                        zip(
                            ("logical_id", "department", "kind", "title", "source_url", "bucket"),
                            (doc_id, *fields),
                            strict=True,
                        )
                    )
                    for doc_id, fields in catalog.items()
                ],
            )
            await conn.execute(
                insert(versions),
                [
                    dict(
                        version_id=uuid4(),
                        logical_id=doc,
                        version_label=version,
                        sha256=sha,
                        source_relative_path=path,
                        config_fingerprint=profile,
                        effective_from=start,
                        effective_to=end,
                        effective_status=status,
                    )
                    for (doc, version), (sha, path, profile, start, end, status) in records.items()
                ],
            )
            await conn.execute(
                insert(policy).values(
                    singleton=1,
                    epoch=1,
                    corpus_version=corpus.input_sha256,
                    as_of=as_of,
                )
            )
            await conn.execute(
                insert(acl),
                [
                    {"logical_id": doc, "persona_id": persona, "allowed": allowed, "epoch": epoch}
                    for (doc, persona), (allowed, epoch) in decisions.items()
                ],
            )
        else:
            stored_catalog = {
                row.logical_id: (row.department, row.kind, row.title, row.source_url, row.bucket)
                for row in await conn.execute(select(documents))
            }
            stored_decisions = {
                (row.logical_id, row.persona_id): (row.allowed, row.epoch)
                for row in await conn.execute(select(acl))
            }
            stored_personas = {
                row.persona_id: (row.department, row.level)
                for row in await conn.execute(select(personas))
            }
            stored_records = {
                (r.logical_id, r.version_label): (
                    r.sha256,
                    r.source_relative_path,
                    r.config_fingerprint,
                    r.effective_from,
                    r.effective_to,
                    r.effective_status,
                )
                for r in await conn.execute(select(versions))
            }
            if (
                stored_records != records
                or state["epoch"] != 1
                or state["corpus_version"] != corpus.input_sha256
                or state["as_of"] != as_of
                or stored_catalog != catalog
                or stored_decisions != decisions
                or stored_personas != PERSONAS
            ):
                raise ValueError("existing_catalog_conflict")
        if accounts:
            await conn.execute(
                insert(users),
                [
                    {
                        "user_id": uuid4(),
                        "username": username,
                        "persona_id": persona,
                        "password_hash": hash_password(password),
                        "active": True,
                    }
                    for username, persona, password in accounts
                ],
            )


async def _apply(
    settings: Settings,
    corpus: ValidatedCorpus,
    accounts: tuple[tuple[str, str, str], ...],
) -> None:
    engine = engine_for(settings)
    try:
        async with asyncio.timeout(settings.request_timeout_seconds):
            await seed(engine, corpus, settings.policy_as_of, accounts)
    finally:
        await engine.dispose()


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Validate or stage Minh An v2 persona/document ACL metadata."
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true")
    mode.add_argument("--apply", action="store_true")
    parser.add_argument("--root", type=Path)
    parser.add_argument("--create-accounts", action="store_true")
    args = parser.parse_args()
    if args.create_accounts and not (args.apply and sys.stdout.isatty()):
        parser.error("--create-accounts requires --apply and an interactive terminal")
    try:
        settings = Settings()
        corpus = validate(args.root or settings.dataset_root)
        _, records, decisions = plan_seed(corpus)
        accounts = (
            tuple(
                (f"ma_test_{persona.lower()}", persona, secrets.token_urlsafe(24))
                for persona in PERSONAS
            )
            if args.create_accounts
            else ()
        )
        if args.apply:
            if settings.database_url is None or settings.live_enabled:
                print('{"status":"BLOCKED","code":"local_seed_database_required"}')
                return 2
            asyncio.run(_apply(settings, corpus, accounts))
    except ManifestError as error:
        print(json.dumps({"status": "BLOCKED", "code": str(error)}))
        return 2
    except (ValidationError, SQLAlchemyError, OSError, ValueError, TimeoutError):
        print('{"status":"BLOCKED","code":"seed_unavailable_or_conflicting_catalog"}')
        return 2
    print(
        json.dumps(
            {
                "status": "PASS",
                "mode": "apply" if args.apply else "dry-run",
                "personas": len(PERSONAS),
                "versions": len(records),
                "logical_acl": len(decisions),
                "allow": corpus.allow,
                "deny": corpus.deny,
            }
        )
    )
    for username, persona, password in accounts:
        print(f"{username}\t{persona}\t{password}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
