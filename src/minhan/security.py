import asyncio
import hashlib
import secrets
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Protocol

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

from minhan.domain import PERSONAS, AuthorizedScope, ErrorCode, Principal, ServiceError

_PASSWORD_HASHER = PasswordHasher()


@dataclass(frozen=True)
class Account:
    principal: Principal
    password_hash: str = field(repr=False)


@dataclass(frozen=True)
class IssuedSession:
    persona: str
    token: str = field(repr=False)
    expires_at: datetime


class Repository(Protocol):
    async def account(self, username: str) -> Account | None: ...
    async def issue(
        self, principal: Principal, token_hash: str, expires_at: datetime, *, verified_hash: str
    ) -> bool: ...
    async def principal(self, token_hash: str) -> Principal | None: ...
    async def revoke(self, token_hash: str) -> None: ...
    async def scope(self, token_hash: str, principal: Principal) -> AuthorizedScope | None: ...


def hash_password(value: str) -> str:
    return _PASSWORD_HASHER.hash(value)


def _verify(password: str, password_hash: str) -> bool:
    try:
        return _PASSWORD_HASHER.verify(password_hash, password)
    except (InvalidHashError, VerificationError):
        return False


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


class AuthService:
    def __init__(self, repo: Repository, ttl: int) -> None:
        self.repo = repo
        self.ttl = ttl
        self.dummy_hash = hash_password(secrets.token_urlsafe(32))

    async def login(
        self, username: str, password: str, *, repository: Repository | None = None
    ) -> IssuedSession:
        repo = repository if repository is not None else self.repo
        try:
            account = await repo.account(username)
        except RuntimeError:
            raise ServiceError(ErrorCode.UNAVAILABLE) from None
        password_hash = account.password_hash if account else self.dummy_hash
        valid = await asyncio.to_thread(_verify, password, password_hash)
        if (
            not valid
            or account is None
            or not account.principal.active
            or account.principal.persona_id not in PERSONAS
        ):
            raise ServiceError(ErrorCode.AUTH_REQUIRED)
        token = secrets.token_urlsafe(32)
        expires_at = datetime.now(UTC) + timedelta(seconds=self.ttl)
        if not await repo.issue(
            account.principal, hash_token(token), expires_at, verified_hash=password_hash
        ):
            raise ServiceError(ErrorCode.AUTH_REQUIRED)
        return IssuedSession(account.principal.persona_id, token, expires_at)
