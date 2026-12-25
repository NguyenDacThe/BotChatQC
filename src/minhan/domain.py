import csv
import hashlib
import re
from dataclasses import dataclass, field
from datetime import date
from enum import StrEnum
from pathlib import Path
from typing import Literal, Protocol
from uuid import UUID


class Persona(StrEnum):
    HR_EMP = "P-01"
    HR_MANAGER = "P-02"
    FIN_EMP = "P-03"
    FIN_MANAGER = "P-04"
    IT_EMP = "P-05"
    IT_MANAGER = "P-06"
    DIRECTOR = "P-07"
    PROBATION = "P-08"


GROUPS = ("G-ALL", "G-NS", "G-NS-QL", "G-TC", "G-TC-QL", "G-IT", "G-BGD", "G-LOCK")


def _load_policy() -> dict[str, dict[str, str]]:
    # Pinned transcription of SRS §2.2. Never derive access from job title.
    data = Path(__file__).with_name("personas.csv").read_text(encoding="utf-8")
    if (
        hashlib.sha256(data.encode()).hexdigest()
        != "34e81456007d61e1eb8682ea7d561968e13727eec1abadb082ecda1481ba3523"
    ):
        raise RuntimeError("invalid_policy")
    return {r["persona_id"]: r for r in csv.DictReader(data.splitlines())}


POLICY_ROWS = _load_policy()
PERSONAS = {p: (r["department"], r["level"]) for p, r in POLICY_ROWS.items()}
BUCKETS = {
    group: frozenset(
        p for p, r in POLICY_ROWS.items() if group != "G-LOCK" and group in r["groups"].split(";")
    )
    for group in GROUPS
}

NEUTRAL_REFUSAL = "Mình không tìm thấy thông tin này trong các tài liệu bạn được xem."
AnswerStatus = Literal["answered", "partial", "not_found"]


class ErrorCode(StrEnum):
    INTERNAL = "internal_error"
    AUTH_REQUIRED = "auth_required"
    PERSONA_INVALID = "PERSONA_INVALID"
    INVALID_REQUEST = "invalid_request"
    NOT_FOUND = "not_found"
    UNAVAILABLE = "unavailable"
    TIMEOUT = "timeout"
    RATE_LIMITED = "rate_limited"
    UPSTREAM_AUTH = "upstream_auth"
    UPSTREAM_ERROR = "upstream_error"
    UNSAFE_RESPONSE = "unsafe_response"
    STALE_SCOPE = "stale_scope"


class ServiceError(Exception):
    def __init__(self, code: ErrorCode) -> None:
        self.code = code
        super().__init__(code.value)


class ProviderError(ServiceError):
    """A sanitized failure from an upstream HTTP service."""


@dataclass(frozen=True)
class Principal:
    user_id: UUID
    persona_id: str
    active: bool = True


@dataclass(frozen=True)
class Document:
    logical_id: str
    bucket: str
    current_version_id: UUID | None
    active: bool


@dataclass(frozen=True)
class DocumentVersion:
    logical_id: str
    version_id: UUID
    active: bool
    effective_from: date
    effective_to: date | None = None


@dataclass(frozen=True)
class AclRule:
    logical_id: str
    persona_id: str
    allowed: bool
    epoch: int


@dataclass(frozen=True)
class Mapping:
    logical_id: str
    version_id: UUID
    dataset_id: str
    document_id: str
    bucket: str
    source_name: str = field(repr=False)
    active: bool = True
    provision_key: str | None = field(default=None, repr=False)


@dataclass(frozen=True)
class ScopeEntry:
    document: Document
    version: DocumentVersion
    rule: AclRule | None
    mapping: Mapping | None


@dataclass(frozen=True)
class AuthorizedScope:
    principal: Principal
    epoch: int
    as_of: date
    mappings: tuple[Mapping, ...]

    def __post_init__(self) -> None:
        if (
            self.principal.active is not True
            or self.principal.persona_id not in PERSONAS
            or type(self.epoch) is not int
            or self.epoch < 1
            or not self.mappings
            or len({(item.logical_id, item.provision_key) for item in self.mappings})
            != len(self.mappings)
            or len(
                {
                    (item.logical_id, item.version_id, item.bucket, item.provision_key is not None)
                    for item in self.mappings
                }
            )
            != len({item.logical_id for item in self.mappings})
            or len({item.document_id for item in self.mappings}) != len(self.mappings)
            or any(
                not (
                    item.active is True
                    and isinstance(item.version_id, UUID)
                    and item.version_id.int != 0
                    and re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", item.dataset_id)
                    and re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", item.document_id)
                    and (
                        item.provision_key is None
                        or re.fullmatch(r"[a-f0-9]{64}", item.provision_key)
                    )
                    and item.source_name.strip()
                    and item.logical_id.strip()
                )
                or self.principal.persona_id not in BUCKETS.get(item.bucket, ())
                for item in self.mappings
            )
        ):
            raise ServiceError(ErrorCode.STALE_SCOPE)
        datasets_by_bucket: dict[str, str] = {}
        buckets_by_dataset: dict[str, str] = {}
        for item in self.mappings:
            if (
                datasets_by_bucket.setdefault(item.bucket, item.dataset_id) != item.dataset_id
                or buckets_by_dataset.setdefault(item.dataset_id, item.bucket) != item.bucket
            ):
                raise ServiceError(ErrorCode.STALE_SCOPE)


def build_scope(
    principal: Principal, epoch: int, as_of: date, entries: tuple[ScopeEntry, ...]
) -> AuthorizedScope | None:
    if (
        principal.active is not True
        or principal.persona_id not in PERSONAS
        or type(epoch) is not int
        or epoch < 1
    ):
        return None
    permitted: list[Mapping] = []
    for entry in entries:
        doc, version, rule, mapping = entry.document, entry.version, entry.rule, entry.mapping
        if (
            doc.active is True
            and version.active is True
            and isinstance(version.version_id, UUID)
            and version.version_id.int != 0
            and doc.current_version_id == version.version_id
            and doc.logical_id == version.logical_id
            and isinstance(version.effective_from, date)
            and version.effective_from <= as_of
            and (version.effective_to is None or as_of < version.effective_to)
            and rule is not None
            and rule.allowed is True
            and type(rule.epoch) is int
            and rule.epoch == epoch
            and rule.logical_id == doc.logical_id
            and rule.persona_id == principal.persona_id
            and mapping is not None
            and mapping.active is True
            and mapping.bucket == doc.bucket
            and mapping.logical_id == doc.logical_id
            and mapping.version_id == version.version_id
            and mapping.dataset_id.strip()
            and mapping.document_id.strip()
            and mapping.source_name.strip()
            and principal.persona_id in BUCKETS.get(doc.bucket, ())
        ):
            permitted.append(mapping)
    if not permitted:
        return None
    return AuthorizedScope(
        principal, epoch, as_of, tuple(sorted(permitted, key=lambda m: m.logical_id))
    )


@dataclass(frozen=True)
class Evidence:
    mapping: Mapping
    chunk_id: str
    excerpt: str = field(repr=False)
    # Relevance is query-specific, not part of a chunk's identity.
    similarity: float | None = field(default=None, compare=False)


class RetrievalPort(Protocol):
    async def retrieve(self, question: str, scope: AuthorizedScope) -> tuple[Evidence, ...]: ...
