"""An offline reviewer pins the complete QA receipt, including the observed chunk hashes."""

import hashlib
from datetime import date, timedelta
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncConnection

from minhan.db import acl, documents, mappings, policy, provisions, registry_pin, versions
from minhan.db import ingestion_jobs as jobs
from minhan.domain import PERSONAS, AuthorizedScope, ErrorCode, ServiceError
from minhan.kb import PROFILE, acl_hash, clean, digest, job_key
from minhan.manifest import ValidatedCorpus, ValidatedDocument

Hash = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]


class Provision(BaseModel):
    """One complete reviewed provision. Page numbers refer to the original PDF."""

    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)
    record: str
    original: Hash
    derivative: Hash
    # The original DOCX used by an existing embedding may differ in styling.
    # Bind reuse to the new review and recheck all page text before publication.
    embedding_origin: Hash | None = None
    ocr_sha256: Hash | None = None
    page: int = Field(gt=0, strict=True)
    last_page: int | None = Field(default=None, gt=0, strict=True)
    article: str = Field(
        pattern=r"^Điều [1-9][0-9]*[a-z]?(, khoản (1 và 2|[1-9][0-9]*(, điểm [a-zđ])?))?$"
    )
    excerpt: str = Field(min_length=16, max_length=12000)
    effective: date
    until: date | None
    as_of: date
    amendment_review: Hash
    transition_review: Hash
    page_review: Hash
    approval: Hash

    @property
    def review_scope(self) -> str:
        excluded = {"approval"}
        if self.embedding_origin is None:
            excluded.add("embedding_origin")
        return digest(self.model_dump(mode="json", exclude=excluded))

    @property
    def key(self) -> str:
        excluded = {k for k in ("last_page", "embedding_origin") if getattr(self, k) is None}
        return digest([PROFILE, self.model_dump(mode="json", exclude=excluded)])

    @property
    def content_key(self) -> str:
        # Approval or date changes invalidate the release, not unchanged embeddings.
        return digest(
            [PROFILE, self.record, self.embedding_origin or self.original, self.derivative]
        )

    @property
    def name(self) -> str:
        return f"law-{self.content_key}.txt"

    @property
    def locator(self) -> str:
        end = f"–{self.last_page}" if self.last_page else ""
        return f"{self.article}, trang PDF {self.page}{end}"

    def paragraphs(self) -> tuple[str, ...]:
        if self.article.endswith(", khoản 1 và 2"):
            article = self.article.split(",")[0]
            return (article + ", khoản 1", article + ", khoản 2")
        return (self.article,)

    def conflicts(self, other: "Provision") -> bool:
        if self.record != other.record:
            return False
        return (
            any(
                a == b or a.startswith(b + ",") or b.startswith(a + ",")
                for a in self.paragraphs()
                for b in other.paragraphs()
            )
            or clean(self.excerpt) in clean(other.excerpt)
            or clean(other.excerpt) in clean(self.excerpt)
        )

    def covers(self, d: ValidatedDocument, day: date) -> bool:
        return (
            d.kind == "PUBLIC_LAW"
            and d.status == "LEGAL_REVIEW_REQUIRED"
            and d.bucket != "G-LOCK"
            and self.record == d.record_id
            and self.original == d.sha256
            and (
                not self.embedding_origin
                or (self.embedding_origin != self.original and d.source.suffix == ".docx")
            )
            and (self.last_page is None or self.page < self.last_page <= self.page + 15)
            and self.effective <= day == self.as_of
            and (self.until is None or day < self.until)
            and self.derivative == hashlib.sha256(self.excerpt.encode()).hexdigest()
        )


class CheckedFile(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    record: str
    version_id: UUID
    dataset_id: str
    document_id: str
    name: str
    chunks: dict[str, str]
    anchors: Literal[True]
    law: Provision | None = None

    # Each span is an exact substring in the immutable reviewed extract.
    spans: dict[str, tuple[int, int]] | None = None

    @property
    def chunk_pin(self) -> str:
        return digest([self.chunks, self.spans]) if self.spans is not None else digest(self.chunks)

    def complete(self) -> bool:
        if not self.law:
            return self.spans is None
        if self.spans is None:
            return list(self.chunks.values()) == [digest(self.law.excerpt)]
        if not 1 <= len(self.chunks) <= 32 or self.chunks.keys() != self.spans.keys():
            return False
        end = 0
        text = self.law.excerpt
        for key, (a, b) in sorted(self.spans.items(), key=lambda row: row[1]):
            if (
                not 0 <= a < b <= len(text)
                or a < end
                or text[end:a].strip()
                or not text[a:b].strip()
                or digest(text[a:b]) != self.chunks[key]
            ):
                return False
            end = b
        return not text[end:].strip()

    def key(self, d: ValidatedDocument) -> str:
        return self.law.content_key if self.law else job_key(d)


class Release(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    manifest: str
    profile: str
    acl: str
    files: list[CheckedFile]

    @property
    def fingerprint(self) -> str:
        return digest(self.model_dump(mode="json", exclude_none=True))

    @property
    def laws(self) -> dict[str, tuple[Provision, ...]]:
        groups: dict[str, list[Provision]] = {}
        for f in self.files:
            if f.law:
                groups.setdefault(f.record, []).append(f.law)
        return {k: tuple(v) for k, v in groups.items()}

    def revise(self, entry: CheckedFile | None, *, remove: str | None = None) -> "Release":
        """Replace one approved locator, or explicitly withdraw it by review key."""
        if (entry is None) == (remove is None) or (entry and not entry.law):
            raise ValueError("invalid_delta")
        keep = []
        found = False
        for previous in self.files:
            if previous.law:
                if remove and previous.law.key == remove:
                    found = True
                    continue
                if (
                    entry
                    and entry.law
                    and previous.record == entry.record
                    and previous.law.article == entry.law.article
                ):
                    if (
                        entry.version_id != previous.version_id
                        or entry.dataset_id != previous.dataset_id
                    ):
                        raise ValueError("changed_version")
                    keep.append(entry)
                    found = True
                    continue
            keep.append(previous)
        if not found:
            if not entry:
                raise ValueError("unknown_provision")
            keep.append(entry)
        return self.model_copy(update={"files": keep})

    def check(self, corpus: ValidatedCorpus, pin: str, as_of: date | None = None) -> None:
        laws = self.laws
        docs = {d.record_id: d for d in corpus.documents}
        identities: dict[str, tuple[UUID, str]] = {}
        for f in self.files:
            identity = (f.version_id, f.dataset_id)
            if identities.setdefault(f.record, identity) != identity or not f.complete():
                raise ValueError("inconsistent_file")
            if f.law and (
                not as_of
                or f.record not in docs
                or not f.law.covers(docs[f.record], as_of)
                or f.name != f.law.name
            ):
                raise ValueError("invalid_law_review")
        for group in laws.values():
            if any(
                review.conflicts(other) for i, review in enumerate(group) for other in group[:i]
            ):
                raise ValueError("overlapping_provisions")
        internal = {d.record_id for d in corpus.documents if eligible(d)}
        expected = internal | laws.keys()
        count = len(internal) + sum(map(len, laws.values()))
        if (
            self.profile != PROFILE
            or self.manifest != corpus.input_sha256
            or self.acl != acl_hash(corpus)
            or self.fingerprint != pin
            or not expected
            or {f.record for f in self.files} != expected
            or len(self.files) != count
            or any(not f.chunks for f in self.files)
            or len({f.document_id for f in self.files}) != count
            or len({f.version_id for f in self.files}) != len(expected)
        ):
            raise ValueError("incomplete_or_unapproved_release")

    def check_scope(self, scope: AuthorizedScope) -> None:
        expected = {f.document_id: f for f in self.files}
        for m in scope.mappings:
            f = expected.get(m.document_id)
            if (
                not f
                or f.version_id != m.version_id
                or (f.law.key if f.law else None) != m.provision_key
                or (f.dataset_id, f.document_id, f.name, f.record.split("@")[0])
                != (
                    m.dataset_id,
                    m.document_id,
                    m.source_name,
                    m.logical_id,
                )
            ):
                raise ServiceError(ErrorCode.STALE_SCOPE)


def eligible(d: ValidatedDocument, law: Provision | None = None, day: date | None = None) -> bool:
    if law:
        return day is not None and law.covers(d, day)
    return (
        d.kind == "SYNTHETIC_INTERNAL"
        and d.bucket != "G-LOCK"
        and d.status in ("CURRENT", "EXPIRED")
    )


def select_versions(
    corpus: ValidatedCorpus, as_of: date, historical: bool, release: Release | None = None
) -> dict[str, ValidatedDocument]:
    result = {}
    groups = release.laws if release and not historical else {}
    for d in corpus.documents:
        if d.record_id in groups:
            # A reviewed provision has its own signed-off day. Omit it
            # on other days without widening the release to the original law.
            if not all(eligible(d, law, as_of) for law in groups[d.record_id]):
                continue
            if d.doc_id in result:
                raise ValueError("ambiguous_version")
            result[d.doc_id] = d
            continue
        if not eligible(d) or not d.effective_from or d.effective_from > as_of:
            continue
        if historical:
            if d.status != "EXPIRED" or not d.effective_to or d.effective_to >= as_of:
                continue
        elif d.effective_to is not None and as_of > d.effective_to:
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
    if not conn.in_transaction():
        raise ValueError("transaction_required")
    async with conn.begin_nested():
        await _publish(conn, corpus, release, pin, as_of, withdraw)


async def _publish(
    conn: AsyncConnection,
    corpus: ValidatedCorpus,
    release: Release,
    pin: str,
    as_of: date,
    withdraw: bool,
) -> None:
    release.check(corpus, pin, as_of)
    state = (await conn.execute(select(policy).with_for_update())).one()
    if state.corpus_version != release.manifest or state.as_of != as_of:
        raise ValueError("stale_policy")
    rules = {
        (r.logical_id, r.persona_id): (r.allowed, r.epoch)
        for r in await conn.execute(select(acl).with_for_update())
    }
    if not withdraw and (
        state.epoch != 1
        or rules != {(d.doc_id, p): (p in d.allowed, 1) for d in corpus.documents for p in PERSONAS}
    ):
        raise ValueError("stale_acl")
    # Roll back to an internal-only receipt by retiring previous derived mappings.
    active = select(provisions.c.job_key).where(provisions.c.release_pin.is_not(None))
    await conn.execute(
        update(jobs).where(jobs.c.idempotency_key.in_(active)).values(stage="indexed_review")
    )
    await conn.execute(
        update(provisions).where(provisions.c.release_pin.is_not(None)).values(release_pin=None)
    )
    current = select_versions(corpus, as_of, False)
    if not withdraw:
        registered = {
            (r.logical_id, r.bucket, r.kind)
            for r in await conn.execute(select(documents).with_for_update())
        }
        if registered != {(d.doc_id, d.bucket, d.kind) for d in corpus.documents}:
            raise ValueError("stale_catalog")
    docs = {d.record_id: d for d in corpus.documents}
    for f in release.files:
        d = docs[f.record]
        if f.law:
            if withdraw:
                continue
            await verify_provision(conn, f, d, None)
            if not withdraw:
                await conn.execute(
                    update(jobs)
                    .where(jobs.c.idempotency_key == f.law.content_key)
                    .values(stage="verified")
                )
                await conn.execute(
                    update(provisions)
                    .where(provisions.c.job_key == f.law.content_key)
                    .values(release_pin=pin)
                )
            continue
        row = (
            await conn.execute(
                select(mappings)
                .join(versions)
                .where(
                    versions.c.logical_id == d.doc_id,
                    versions.c.config_fingerprint == corpus.registry_pin,
                    versions.c.effective_status == d.status,
                    versions.c.effective_from == d.effective_from,
                    versions.c.effective_to
                    == (d.effective_to + timedelta(days=1) if d.effective_to else None),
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


async def verify_provision(
    conn: AsyncConnection, f: CheckedFile, d: ValidatedDocument, pin: str | None
) -> None:
    if not f.law:
        raise ValueError("missing_review")
    stmt = (
        select(provisions.c.job_key)
        .join(jobs, jobs.c.idempotency_key == provisions.c.job_key)
        .join(versions, versions.c.version_id == jobs.c.version_id)
        .join(mappings, mappings.c.version_id == versions.c.version_id)
        .join(documents, documents.c.logical_id == versions.c.logical_id)
        .where(
            provisions.c.release_pin == pin,
            provisions.c.job_key == f.law.content_key,
            jobs.c.stage == ("verified" if pin else "indexed_review"),
            jobs.c.version_id == f.version_id,
            mappings.c.dataset_id == f.dataset_id,
            mappings.c.document_id != f.document_id,
            mappings.c.bucket == d.bucket,
            ~mappings.c.active,
            ~versions.c.active,
            ~documents.c.active,
            documents.c.bucket == d.bucket,
            documents.c.kind == d.kind,
            versions.c.logical_id == d.doc_id,
            versions.c.sha256 == d.registry_sha256,
            versions.c.version_label == d.version,
            versions.c.effective_status == d.status,
            versions.c.config_fingerprint == select(registry_pin).scalar_subquery(),
            provisions.c.dataset_id == f.dataset_id,
            provisions.c.document_id == f.document_id,
            provisions.c.source_name == f.name,
            provisions.c.chunk_pin == f.chunk_pin,
        )
    )
    if not await conn.scalar(stmt if pin else stmt.with_for_update()):
        raise ValueError("stale_provision")
