from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import date, datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Column,
    Date,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Integer,
    MetaData,
    Numeric,
    String,
    Table,
    Text,
    UniqueConstraint,
    Uuid,
    and_,
    case,
    false,
    func,
    insert,
    select,
    text,
    update,
)
from sqlalchemy.engine import RowMapping
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.sql.elements import ColumnElement

from minhan.config import Settings
from minhan.domain import (
    BUCKETS,
    PERSONAS,
    AclRule,
    AuthorizedScope,
    Document,
    DocumentVersion,
    Mapping,
    Principal,
    ScopeEntry,
    build_scope,
)
from minhan.manifest import GAZETTE, ORIGINAL, WORD
from minhan.security import Account

SCHEMA_REVISION = "0010_citation_origin"
metadata = MetaData(
    naming_convention={
        "ix": "ix_%(table_name)s_%(column_0_name)s",
        "uq": "uq_%(table_name)s_%(column_0_name)s",
        "ck": "ck_%(table_name)s_%(constraint_name)s",
        "fk": "fk_%(table_name)s_%(column_0_name)s",
        "pk": "pk_%(table_name)s",
    }
)


def _enum(column: str, values: tuple[str, ...]) -> CheckConstraint:
    options = ", ".join(f"'{value}'" for value in values)
    return CheckConstraint(f"{column} IN ({options})", name=column)


personas = Table(
    "personas",
    metadata,
    Column("persona_id", String(24), primary_key=True),
    Column("department", String(8), nullable=False),
    Column("level", String(12), nullable=False),
    Column("active", Boolean, nullable=False, server_default=false()),
    CheckConstraint(
        " OR ".join(
            f"(persona_id = '{name}' AND department = '{dept}' AND level = '{level}')"
            for name, (dept, level) in PERSONAS.items()
        ),
        name="identity",
    ),
)
users = Table(
    "users",
    metadata,
    Column("user_id", Uuid, primary_key=True),
    Column("username", String(64), nullable=False, unique=True),
    Column("password_hash", Text, nullable=False),
    Column("persona_id", ForeignKey("personas.persona_id"), nullable=False),
    Column("active", Boolean, nullable=False, server_default=false()),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    Column("updated_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    CheckConstraint("password_hash LIKE '$argon2id$%'", name="argon2id"),
)
sessions = Table(
    "sessions",
    metadata,
    Column("token_hash", String(64), primary_key=True),
    Column("user_id", ForeignKey("users.user_id"), nullable=False, index=True),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    Column("expires_at", DateTime(timezone=True), nullable=False),
    Column("revoked_at", DateTime(timezone=True)),
    CheckConstraint("token_hash ~ '^[0-9a-f]{64}$'", name="hash"),
)
documents = Table(
    "documents",
    metadata,
    Column("logical_id", String(16), primary_key=True),
    Column("department", String(8), nullable=False),
    Column("kind", String(24), nullable=False),
    Column("title", Text, nullable=False),
    Column("source_url", Text),
    Column("bucket", String(24), nullable=False),
    Column("active", Boolean, nullable=False, server_default=false()),
    Column("current_version_id", Uuid),
    ForeignKeyConstraint(
        ["logical_id", "current_version_id"],
        ["document_versions.logical_id", "document_versions.version_id"],
        use_alter=True,
        name="fk_documents_current_version",
    ),
    CheckConstraint("NOT active OR current_version_id IS NOT NULL", name="current_version"),
    _enum("department", ("NS", "TC", "IT", "BGD", "COMMON")),
    _enum("kind", ("PUBLIC_LAW", "SYNTHETIC_INTERNAL")),
    _enum("bucket", tuple(BUCKETS)),
    CheckConstraint("NOT active OR bucket <> 'G-LOCK'", name="locked"),
)
versions = Table(
    "document_versions",
    metadata,
    Column("version_id", Uuid, primary_key=True),
    Column("logical_id", ForeignKey("documents.logical_id"), nullable=False),
    Column("sha256", String(64), nullable=False),
    Column("source_relative_path", Text, nullable=False),
    Column("config_fingerprint", String(64), nullable=False),
    Column("parser_fingerprint", String(64)),
    Column("embedding_fingerprint", String(64)),
    Column("version_label", String(24), nullable=False),
    Column("effective_status", String(24), nullable=False),
    Column("effective_from", Date),
    UniqueConstraint("logical_id", "version_label", name="uq_document_versions_label"),
    CheckConstraint(
        "NOT active OR (effective_status='CURRENT' AND effective_from IS NOT NULL AND effective_to IS NULL)",
        name="publication",
    ),
    CheckConstraint(
        """(effective_status='CURRENT' AND effective_from IS NOT NULL AND effective_to IS NULL AND version_label IN ('1.0','2.0'))
        OR (effective_status='EXPIRED' AND version_label='1.0' AND effective_from IS NOT NULL AND effective_to IS NOT NULL)
        OR (effective_status='LOCKED_DRAFT' AND version_label='0.1' AND effective_from IS NULL)
        OR (effective_status='LEGAL_REVIEW_REQUIRED' AND version_label='original')""",
        name="status",
    ),
    Column("effective_to", Date),
    Column("active", Boolean, nullable=False, server_default=false()),
    UniqueConstraint("logical_id", "version_id", name="uq_document_versions_logical_version"),
    UniqueConstraint(
        "logical_id", "sha256", "config_fingerprint", name="uq_document_versions_content"
    ),
    CheckConstraint("sha256 ~ '^[0-9a-f]{64}$'", name="sha256"),
    CheckConstraint("config_fingerprint ~ '^[0-9a-f]{64}$'", name="profile"),
    CheckConstraint(
        "(parser_fingerprint IS NULL AND embedding_fingerprint IS NULL) OR "
        "(parser_fingerprint IS NOT NULL AND embedding_fingerprint IS NOT NULL "
        "AND parser_fingerprint ~ '^[0-9a-f]{64}$' AND embedding_fingerprint ~ '^[0-9a-f]{64}$')",
        name="component_profiles",
    ),
    CheckConstraint(
        "effective_to IS NULL OR effective_to > effective_from", name="effective_interval"
    ),
)
acl = Table(
    "document_acl",
    metadata,
    Column("logical_id", ForeignKey("documents.logical_id"), primary_key=True),
    Column("persona_id", ForeignKey("personas.persona_id"), primary_key=True),
    Column("allowed", Boolean, nullable=False),
    Column("epoch", Integer, nullable=False),
    CheckConstraint("epoch > 0", name="epoch"),
)
mappings = Table(
    "ragflow_mapping",
    metadata,
    Column("version_id", ForeignKey("document_versions.version_id"), primary_key=True),
    Column("dataset_id", String(128), nullable=False),
    Column("document_id", String(128), nullable=False, unique=True),
    Column("bucket", String(24), nullable=False),
    Column("source_name", Text, nullable=False),
    Column("active", Boolean, nullable=False, server_default=false()),
    CheckConstraint(
        "btrim(dataset_id) <> '' AND btrim(document_id) <> '' AND btrim(source_name) <> ''",
        name="ids",
    ),
    _enum("bucket", tuple(BUCKETS)),
    CheckConstraint("NOT active OR bucket <> 'G-LOCK'", name="locked"),
)
policy = Table(
    "policy_state",
    metadata,
    Column("singleton", Integer, primary_key=True, autoincrement=False),
    Column("epoch", Integer, nullable=False),
    Column("corpus_version", String(64), nullable=False),
    Column("as_of", Date, nullable=False),
    CheckConstraint("singleton = 1", name="singleton"),
    CheckConstraint("epoch > 0", name="epoch"),
)
# The gazette revises sources only. The original version identities and
# RAGFlow parent mappings are immutable, including their creation fingerprint.
registry_pin = case(
    (policy.c.corpus_version.in_((GAZETTE, WORD)), ORIGINAL), else_=policy.c.corpus_version
)

ingestion_jobs = Table(
    "ingestion_jobs",
    metadata,
    Column("job_id", Uuid, primary_key=True),
    Column("idempotency_key", String(128), nullable=False, unique=True),
    Column("version_id", ForeignKey("document_versions.version_id"), nullable=False),
    Column("stage", String(24), nullable=False),
    Column("started_at", DateTime(timezone=True), nullable=False),
    Column("finished_at", DateTime(timezone=True)),
    Column("error_code", String(48)),
    CheckConstraint("finished_at IS NULL OR finished_at >= started_at", name="time_order"),
    CheckConstraint(
        "error_code IS NULL OR error_code ~ '^[a-z][a-z0-9_]{0,47}$'", name="error_code"
    ),
    _enum(
        "stage",
        (
            "planned",
            "uploaded",
            "parsing",
            "quarantined",
            "verified",
            "failed",
            "indexed_locked",
            "indexed_review",
        ),
    ),
)

# A derivative never replaces the original catalog version or its mapping.
provisions = Table(
    "provision_mapping",
    metadata,
    Column("job_key", String(128), ForeignKey("ingestion_jobs.idempotency_key"), primary_key=True),
    Column("dataset_id", String(128), nullable=False),
    Column("document_id", String(128), nullable=False, unique=True),
    Column("source_name", Text, nullable=False),
    Column("chunk_pin", String(64)),
    Column("release_pin", String(64)),
)

request_trace = Table(
    "request_trace",
    metadata,
    Column("request_id", Uuid, primary_key=True),
    Column("user_id", ForeignKey("users.user_id", ondelete="SET NULL")),
    Column("profile_id", String(40), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    Column("outcome", String(16), nullable=False),
    Column("total_ms", Integer, nullable=False),
    Column("auth_ms", Integer),
    Column("retrieval_ms", Integer),
    Column("generation_ms", Integer),
    Column("verification_ms", Integer),
    Column("input_tokens", Integer),
    Column("output_tokens", Integer),
    Column("cost_usd", Numeric(14, 8)),
    _enum("outcome", ("ok", "error", "declined", "unavailable", "timeout")),
    CheckConstraint(
        "total_ms >= 0 AND auth_ms >= 0 AND retrieval_ms >= 0 "
        "AND generation_ms >= 0 AND verification_ms >= 0",
        name="duration",
    ),
    CheckConstraint(
        "(input_tokens IS NULL AND output_tokens IS NULL) OR "
        "(input_tokens IS NOT NULL AND output_tokens IS NOT NULL "
        "AND input_tokens >= 0 AND output_tokens >= 0)",
        name="usage",
    ),
    CheckConstraint("cost_usd >= 0 AND cost_usd <> 'NaN'::numeric", name="cost"),
)

citation_sources = Table(
    "citation_sources",
    metadata,
    Column("citation_id", Uuid, primary_key=True),
    Column(
        "request_id", ForeignKey("request_trace.request_id", ondelete="CASCADE"), nullable=False
    ),
    Column("token_hash", ForeignKey("sessions.token_hash", ondelete="CASCADE"), nullable=False),
    Column(
        "version_id", ForeignKey("document_versions.version_id", ondelete="CASCADE"), nullable=False
    ),
    Column("locator", Text, nullable=False),
    Column("historical", Boolean, nullable=False),
    Column("reference_date", Date),
    Column("chunk_id", String(128)),
    Column("witness", String(64)),
    Column("release_pin", String(64), nullable=False),
)

eval_runs = Table(
    "eval_runs",
    metadata,
    Column("run_id", Uuid, primary_key=True),
    Column("split", String(16), nullable=False),
    Column("git_revision", String(64)),
    Column("corpus_version", String(64), nullable=False),
    Column("model_profile", String(40), nullable=False),
    Column("config_fingerprint", String(64), nullable=False),
    Column("result_count", Integer, nullable=False),
    Column("artifact_ref", String(256), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    _enum("split", ("synthetic_smoke", "dev", "holdout")),
    CheckConstraint("config_fingerprint ~ '^[0-9a-f]{64}$'", name="fingerprint"),
    CheckConstraint("result_count >= 0", name="result_count"),
    CheckConstraint(
        "artifact_ref ~ '^artifacts/(local|reports)/[a-zA-Z0-9_./-]+$' "
        "AND position('..' in artifact_ref) = 0",
        name="artifact_path",
    ),
)

_account = users.join(personas, users.c.persona_id == personas.c.persona_id)
_authenticated = _account.join(sessions, users.c.user_id == sessions.c.user_id)


def _active_session(token_hash: str) -> ColumnElement[bool]:
    return and_(
        sessions.c.token_hash == token_hash,
        # The users_touch_updated_at trigger invalidates every pre-change login,
        # including a persona reassignment followed by a change back.
        sessions.c.created_at >= users.c.updated_at,
        users.c.active.is_(True),
        personas.c.active.is_(True),
        sessions.c.expires_at > func.clock_timestamp(),
        sessions.c.revoked_at.is_(None),
    )


def _principal(row: RowMapping) -> Principal:
    return Principal(row["user_id"], row["persona"], bool(row["active"]))


def engine_for(settings: Settings) -> AsyncEngine:
    if settings.database_url is None:
        raise ValueError("DATABASE_URL is required")
    return create_async_engine(
        settings.database_url.get_secret_value(),
        hide_parameters=True,
        pool_size=settings.max_concurrency,
        pool_pre_ping=True,
        max_overflow=0,
        pool_timeout=settings.dependency_timeout_seconds,
        connect_args={
            "timeout": settings.dependency_timeout_seconds,
            "server_settings": {"timezone": "UTC"},
        },
    )


async def revision_matches(engine: AsyncEngine) -> bool:
    async with engine.connect() as conn:
        return (
            await conn.execute(text("SELECT version_num FROM alembic_version"))
        ).scalars().all() == [SCHEMA_REVISION]


def _entry(row: RowMapping) -> ScopeEntry:
    doc_id, version_id = row["logical_id"], row["version_id"]
    return ScopeEntry(
        Document(doc_id, row["doc_bucket"], version_id, row["doc_active"]),
        DocumentVersion(
            doc_id, version_id, row["version_active"], row["effective_from"], row["effective_to"]
        ),
        AclRule(doc_id, row["persona_id"], row["allowed"], row["acl_epoch"]),
        Mapping(
            doc_id,
            version_id,
            row["dataset_id"],
            row["document_id"],
            row["mapping_bucket"],
            row["source_name"],
            row["mapping_active"],
        ),
    )


class PostgresRepository:
    def __init__(
        self,
        engine: AsyncEngine | async_sessionmaker[AsyncSession],
        as_of: date,
        *,
        session: AsyncSession | None = None,
    ) -> None:
        self.sessions = (
            async_sessionmaker(engine, expire_on_commit=False)
            if isinstance(engine, AsyncEngine)
            else engine
        )
        self.session = session
        # The published ACL snapshot and the requested policy day are independent.
        self.as_of = as_of
        self.reference_date = as_of

    def for_day(self, day: date) -> "PostgresRepository":
        view = PostgresRepository(self.sessions, self.as_of, session=self.session)
        view.reference_date = day
        return view

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[AsyncSession]:
        if self.session is None:
            async with self.sessions.begin() as session:
                yield session
        else:
            async with self.session.begin():
                yield self.session

    async def account(self, username: str) -> Account | None:
        query = (
            select(
                users.c.user_id,
                users.c.persona_id.label("persona"),
                users.c.password_hash,
                and_(users.c.active, personas.c.active).label("active"),
            )
            .select_from(_account)
            .where(users.c.username == username)
        )
        async with self.transaction() as conn:
            row = (await conn.execute(query)).mappings().one_or_none()
        return Account(_principal(row), row["password_hash"]) if row else None

    async def issue(
        self,
        principal: Principal,
        token_hash: str,
        expires_at: datetime,
        *,
        verified_hash: str | None = None,
    ) -> bool:
        query = (
            select(users.c.user_id)
            .select_from(_account)
            .where(
                users.c.user_id == principal.user_id,
                users.c.persona_id == principal.persona_id,
                users.c.active.is_(True),
                personas.c.active.is_(True),
            )
            .with_for_update()
        )
        if verified_hash is not None:
            query = query.where(users.c.password_hash == verified_hash)
        async with self.transaction() as conn:
            # Serialize issuance with publishing even the first policy row.
            await conn.execute(text("LOCK TABLE policy_state IN SHARE MODE"))
            if (await conn.scalar(query)) is None:
                return False
            await conn.execute(
                insert(sessions).values(
                    token_hash=token_hash,
                    user_id=principal.user_id,
                    created_at=func.clock_timestamp(),
                    expires_at=expires_at,
                )
            )
        return True

    async def principal(self, token_hash: str) -> Principal | None:
        query = (
            select(
                users.c.user_id,
                users.c.persona_id.label("persona"),
                users.c.active,
            )
            .select_from(_authenticated)
            .where(_active_session(token_hash))
        )
        async with self.transaction() as conn:
            row = (await conn.execute(query)).mappings().one_or_none()
        return _principal(row) if row else None

    async def revoke(self, token_hash: str) -> None:
        async with self.transaction() as conn:
            await conn.execute(
                update(sessions)
                .where(
                    sessions.c.token_hash == token_hash,
                    sessions.c.revoked_at.is_(None),
                )
                .values(revoked_at=func.clock_timestamp())
            )

    async def scope(self, token_hash: str, principal: Principal) -> AuthorizedScope | None:
        joins = (
            _authenticated.join(acl, acl.c.persona_id == users.c.persona_id)
            .join(documents, documents.c.logical_id == acl.c.logical_id)
            .join(
                versions,
                and_(
                    versions.c.logical_id == documents.c.logical_id,
                    versions.c.version_id == documents.c.current_version_id,
                ),
            )
            .join(mappings, mappings.c.version_id == versions.c.version_id)
            .join(policy, policy.c.singleton == 1)
        )
        query = (
            select(
                documents.c.logical_id,
                documents.c.bucket.label("doc_bucket"),
                documents.c.active.label("doc_active"),
                versions.c.version_id,
                versions.c.effective_from,
                versions.c.effective_to,
                versions.c.active.label("version_active"),
                acl.c.persona_id,
                acl.c.allowed,
                acl.c.epoch.label("acl_epoch"),
                mappings.c.dataset_id,
                mappings.c.document_id,
                mappings.c.source_name,
                mappings.c.bucket.label("mapping_bucket"),
                mappings.c.active.label("mapping_active"),
                policy.c.epoch,
                policy.c.as_of,
            )
            .select_from(joins)
            .where(
                _active_session(token_hash),
                users.c.user_id == principal.user_id,
                users.c.persona_id == principal.persona_id,
                policy.c.as_of == self.as_of,
                versions.c.effective_status == "CURRENT",
                versions.c.effective_from.is_not(None),
                versions.c.config_fingerprint == registry_pin,
                documents.c.kind == "SYNTHETIC_INTERNAL",
                acl.c.epoch == policy.c.epoch,
                acl.c.allowed.is_(True),
            )
        )
        async with self.transaction() as conn:
            rows = (await conn.execute(query)).mappings().all()
        if not rows:
            return None
        return build_scope(principal, rows[0]["epoch"], self.as_of, tuple(map(_entry, rows)))
