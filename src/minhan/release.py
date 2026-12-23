"""An offline reviewer pins the complete QA receipt, including the observed chunk hashes."""

from datetime import date
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncConnection

from minhan.db import documents, mappings, policy, versions
from minhan.db import ingestion_jobs as jobs
from minhan.domain import AuthorizedScope, ErrorCode, ServiceError
from minhan.kb import PROFILE, acl_hash, digest, job_key
from minhan.manifest import ValidatedCorpus, ValidatedDocument


class CheckedFile(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    record: str
    version_id: UUID
    dataset_id: str
    document_id: str
    name: str
    chunks: dict[str, str]
    anchors: Literal[True]


class Release(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    manifest: str
    profile: str
    acl: str
    files: list[CheckedFile]

    @property
    def fingerprint(self) -> str:
        return digest(self.model_dump(mode="json"))

    def check(self, corpus: ValidatedCorpus, pin: str) -> None:
        expected = {d.record_id for d in corpus.documents if eligible(d)}
        if (
            self.profile != PROFILE
            or self.manifest != corpus.input_sha256
            or self.acl != acl_hash(corpus)
            or self.fingerprint != pin
            or not expected
            or {f.record for f in self.files} != expected
            or len(self.files) != len(expected)
            or any(not f.chunks for f in self.files)
            or len({f.document_id for f in self.files}) != len(expected)
            or len({f.version_id for f in self.files}) != len(expected)
        ):
            raise ValueError("incomplete_or_unapproved_release")

    def check_scope(self, scope: AuthorizedScope) -> None:
        expected = {f.version_id: f for f in self.files}
        for m in scope.mappings:
            f = expected.get(m.version_id)
            if not f or (f.dataset_id, f.document_id, f.name, f.record.split("@")[0]) != (
                m.dataset_id,
                m.document_id,
                m.source_name,
                m.logical_id,
            ):
                raise ServiceError(ErrorCode.STALE_SCOPE)


def eligible(d: ValidatedDocument) -> bool:
    return (
        d.kind == "SYNTHETIC_INTERNAL"
        and d.bucket != "G-LOCK"
        and d.status in ("CURRENT", "EXPIRED")
    )


def select_versions(
    corpus: ValidatedCorpus, as_of: date, historical: bool
) -> dict[str, ValidatedDocument]:
    result = {}
    for d in corpus.documents:
        if not eligible(d) or not d.effective_from or d.effective_from > as_of:
            continue
        if historical:
            if d.status != "EXPIRED" or not d.effective_to or d.effective_to >= as_of:
                continue
        elif d.status != "CURRENT" or d.effective_to:
            continue
        if d.doc_id in result:
            raise ValueError("ambiguous_version")
        result[d.doc_id] = d
    return result


async def publish(
    conn: AsyncConnection,
    corpus: ValidatedCorpus,
    release: Release,
    pin: str,
    as_of: date,
    *,
    withdraw: bool = False,
) -> None:
    release.check(corpus, pin)
    state = (await conn.execute(select(policy).with_for_update())).one()
    if state.corpus_version != release.manifest or state.as_of != as_of:
        raise ValueError("stale_policy")
    current = select_versions(corpus, as_of, False)
    docs = {d.record_id: d for d in corpus.documents}
    for f in release.files:
        d = docs[f.record]
        row = (
            await conn.execute(
                select(mappings)
                .join(versions)
                .where(
                    versions.c.logical_id == d.doc_id,
                    versions.c.sha256 == d.sha256,
                    versions.c.version_label == d.version,
                    mappings.c.version_id == f.version_id,
                    mappings.c.bucket == d.bucket,
                    mappings.c.dataset_id == f.dataset_id,
                    mappings.c.document_id == f.document_id,
                    mappings.c.source_name == f.name,
                )
                .with_for_update()
            )
        ).one()
        key = job_key(d)
        job = (
            await conn.execute(
                select(jobs)
                .where(jobs.c.version_id == row.version_id, jobs.c.idempotency_key == key)
                .with_for_update()
            )
        ).one()
        if not withdraw and job.stage not in ("parsing", "verified"):
            raise ValueError("unreviewed_job")
        await conn.execute(
            update(jobs)
            .where(jobs.c.job_id == job.job_id)
            .values(stage="parsing" if withdraw else "verified")
        )
        if d.doc_id in current and current[d.doc_id] == d:
            await conn.execute(
                update(mappings)
                .where(mappings.c.version_id == row.version_id)
                .values(active=not withdraw)
            )
            await conn.execute(
                update(versions)
                .where(versions.c.version_id == row.version_id)
                .values(active=not withdraw)
            )
            await conn.execute(
                update(documents)
                .where(documents.c.logical_id == d.doc_id)
                .values(
                    active=not withdraw, current_version_id=None if withdraw else row.version_id
                )
            )
