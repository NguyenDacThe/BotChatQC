import json
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from uuid import UUID, uuid4

from minhan.domain import (
    AclRule,
    AuthorizedScope,
    Document,
    DocumentVersion,
    Evidence,
    Mapping,
    Principal,
    ScopeEntry,
    build_scope,
)
from minhan.llm import Budget, Candidate, Verification
from minhan.security import Account, hash_password

AS_OF = date(2026, 12, 19)
QUESTION = "Điều kiện kiểm thử là gì?"
EXCERPT = "Kết quả tổng hợp là đạt khi đủ 2 bước."
USER = Principal(UUID(int=1), "P-01")
PASSWORD = "synthetic-test-password"
TOKEN = "a" * 43


def record(
    doc: str = "SYN-01", *, principal: Principal = USER, bucket: str = "G-ALL"
) -> ScopeEntry:
    version = uuid4()
    return ScopeEntry(
        Document(doc, bucket, version, True),
        DocumentVersion(doc, version, True, AS_OF),
        AclRule(doc, principal.persona_id, True, 1),
        Mapping(doc, version, f"dataset-{bucket}", f"rf-{doc}", bucket, f"{doc}.pdf"),
    )


def permitted() -> AuthorizedScope:
    scope = build_scope(USER, 1, AS_OF, (record(),))
    assert scope is not None
    return scope


def chunk(scope: AuthorizedScope, *, chunk_id: str = "chunk-1") -> dict[str, object]:
    mapping = scope.mappings[0]
    return {
        "id": chunk_id,
        "dataset_id": mapping.dataset_id,
        "document_id": mapping.document_id,
        "content": EXCERPT,
        "document_keyword": mapping.source_name,
        "document_metadata": {
            "logical_id": mapping.logical_id,
            "version_id": str(mapping.version_id),
        },
        "similarity": 0.85,
    }


@dataclass
class FixtureRepo:
    entries: tuple[ScopeEntry, ...] = field(default_factory=lambda: (record(),))
    user: Principal = USER
    sessions: dict[str, datetime] = field(default_factory=dict)
    password_hash: str = field(default_factory=lambda: hash_password(PASSWORD), repr=False)
    epoch: int = 1

    async def account(self, username: str) -> Account | None:
        return Account(self.user, self.password_hash) if username == "synthetic" else None

    async def issue(
        self, principal: Principal, token_hash: str, expires_at: datetime, *, verified_hash: str
    ) -> bool:
        if principal != self.user or not principal.active or verified_hash != self.password_hash:
            return False
        self.sessions[token_hash] = expires_at
        return True

    async def principal(self, token_hash: str) -> Principal | None:
        expiry = self.sessions.get(token_hash)
        return self.user if expiry and expiry > datetime.now(UTC) and self.user.active else None

    async def revoke(self, token_hash: str) -> None:
        self.sessions.pop(token_hash, None)

    async def scope(self, token_hash: str, principal: Principal) -> AuthorizedScope | None:
        if await self.principal(token_hash) != principal:
            return None
        return build_scope(principal, self.epoch, AS_OF, self.entries)


@dataclass
class FixtureModel:
    calls: int = 0
    foreign_id: bool = False

    async def generate(self, question: str, evidence: tuple[Evidence, ...], budget: Budget) -> str:
        self.calls += 1
        return json.dumps(
            {
                "status": "answered",
                "claims": [
                    {
                        "text": EXCERPT,
                        "evidence_ids": ["foreign" if self.foreign_id else evidence[0].chunk_id],
                    }
                ],
            }
        )


class ExtractiveVerifier:
    async def verify(
        self,
        question: str,
        candidate: Candidate,
        evidence: tuple[Evidence, ...],
        budget: Budget,
    ) -> Verification:
        by_id = {item.chunk_id: item.excerpt for item in evidence}
        return Verification(
            tuple(
                all(claim.text == by_id[key] for key in claim.evidence_ids)
                for claim in candidate.claims
            )
        )
