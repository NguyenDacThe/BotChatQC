from dataclasses import dataclass, field
from datetime import date
from enum import StrEnum
from typing import Literal, Protocol
from uuid import UUID


class Department(StrEnum):
    HR = "HR"
    FIN = "FIN"
    IT = "IT"
    COMMON = "COMMON"
    EXEC = "EXEC"


class Persona(StrEnum):
    HR_EMP = "HR_EMP"
    HR_MANAGER = "HR_MANAGER"
    FIN_EMP = "FIN_EMP"
    FIN_MANAGER = "FIN_MANAGER"
    IT_EMP = "IT_EMP"
    IT_MANAGER = "IT_MANAGER"
    DIRECTOR = "DIRECTOR"


PERSONAS: dict[str, tuple[str, str]] = {
    Persona.HR_EMP: (Department.HR, "EMPLOYEE"),
    Persona.HR_MANAGER: (Department.HR, "MANAGER"),
    Persona.FIN_EMP: (Department.FIN, "EMPLOYEE"),
    Persona.FIN_MANAGER: (Department.FIN, "MANAGER"),
    Persona.IT_EMP: (Department.IT, "EMPLOYEE"),
    Persona.IT_MANAGER: (Department.IT, "MANAGER"),
    Persona.DIRECTOR: (Department.EXEC, "DIRECTOR"),
}
BUCKETS = {
    "vc-all": frozenset(PERSONAS),
    **{
        f"vc-{dept.lower()}-team": frozenset((f"{dept}_EMP", f"{dept}_MANAGER", "DIRECTOR"))
        for dept in ("HR", "FIN", "IT")
    },
    **{
        f"vc-{dept.lower()}-manager": frozenset((f"{dept}_MANAGER", "DIRECTOR"))
        for dept in ("HR", "FIN", "IT")
    },
    "vc-director": frozenset(("DIRECTOR",)),
}

NEUTRAL_REFUSAL = "Không tìm thấy thông tin phù hợp trong tài liệu bạn có thể truy cập."
AnswerStatus = Literal["answered", "partial", "not_found"]


class ErrorCode(StrEnum):
    AUTH_REQUIRED = "auth_required"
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
            not self.principal.active
            or self.principal.persona_id not in PERSONAS
            or self.epoch < 1
            or not self.mappings
            or len({item.logical_id for item in self.mappings}) != len(self.mappings)
            or len({item.document_id for item in self.mappings}) != len(self.mappings)
            or any(
                not (
                    item.active
                    and item.dataset_id.strip()
                    and item.document_id.strip()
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
    if not principal.active or principal.persona_id not in PERSONAS or epoch < 1:
        return None
    permitted: list[Mapping] = []
    for entry in entries:
        doc, version, rule, mapping = entry.document, entry.version, entry.rule, entry.mapping
        if (
            doc.active
            and version.active
            and doc.current_version_id == version.version_id
            and doc.logical_id == version.logical_id
            and version.effective_from <= as_of
            and (version.effective_to is None or as_of < version.effective_to)
            and rule is not None
            and rule.allowed is True
            and rule.epoch == epoch
            and rule.logical_id == doc.logical_id
            and rule.persona_id == principal.persona_id
            and mapping is not None
            and mapping.active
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


class RetrievalPort(Protocol):
    async def retrieve(self, question: str, scope: AuthorizedScope) -> tuple[Evidence, ...]: ...
