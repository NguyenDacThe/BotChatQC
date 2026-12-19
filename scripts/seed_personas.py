import argparse
import asyncio
import json
import secrets
import sys
from datetime import date
from pathlib import Path
from uuid import uuid4

from pydantic import ValidationError
from sqlalchemy import insert, select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine

from vibecoding.config import Settings
from vibecoding.db import acl, documents, engine_for, personas, policy, revision_matches, users
from vibecoding.domain import PERSONAS
from vibecoding.manifest import ManifestError, ValidatedCorpus, validate
from vibecoding.security import hash_password


async def seed(
    engine: AsyncEngine,
    corpus: ValidatedCorpus,
    as_of: date,
    accounts: tuple[tuple[str, str, str], ...] = (),
) -> None:
    if not await revision_matches(engine):
        raise ValueError("migration_required")
    catalog = {
        doc.doc_id: (doc.department, doc.kind, doc.title, doc.source_url, doc.bucket)
        for doc in corpus.documents
    }
    decisions = {
        (doc.doc_id, persona): (persona in doc.allowed, 1)
        for doc in corpus.documents
        for persona in PERSONAS
    }
    async with engine.begin() as conn:
        # Serialize import and account creation inside the isolated app DB.
        await conn.execute(text("LOCK TABLE policy_state IN EXCLUSIVE MODE"))
        state = (await conn.execute(select(policy))).mappings().one_or_none()
        if state is None:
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
            if (
                state["epoch"] != 1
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
        description="Validate or stage v1 persona/document ACL metadata."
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
        accounts = (
            tuple(
                (f"vc_test_{persona.lower()}", persona, secrets.token_urlsafe(24))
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
