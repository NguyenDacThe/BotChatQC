from dataclasses import dataclass
from decimal import Decimal
from typing import Protocol, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from vibecoding.domain import AnswerStatus, ErrorCode, Evidence, ServiceError


@dataclass(frozen=True)
class Budget:
    timeout_seconds: float
    max_calls: int
    max_context_chars: int
    max_completion_tokens: int
    hard_cost_usd: Decimal


class Claim(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", hide_input_in_errors=True, frozen=True)

    text: str = Field(min_length=1, max_length=2000, repr=False)
    evidence_ids: list[str] = Field(min_length=1, max_length=5, repr=False)


class Candidate(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", hide_input_in_errors=True, frozen=True)

    status: AnswerStatus
    claims: list[Claim] = Field(max_length=5, repr=False)

    @model_validator(mode="after")
    def verify_shape(self) -> Self:
        if (self.status == "not_found") != (not self.claims):
            raise ValueError("claims inconsistent with status")
        if any(
            not claim.text.strip() or len(set(claim.evidence_ids)) != len(claim.evidence_ids)
            for claim in self.claims
        ):
            raise ValueError("empty claim or duplicate evidence")
        return self


@dataclass(frozen=True)
class Verification:
    supported: tuple[bool, ...]


class ModelPort(Protocol):
    async def generate(
        self,
        question: str,
        evidence: tuple[Evidence, ...],
        budget: Budget,
    ) -> str: ...


class VerifierPort(Protocol):
    async def verify(
        self,
        question: str,
        candidate: Candidate,
        evidence: tuple[Evidence, ...],
        budget: Budget,
    ) -> Verification: ...


class DisabledModel:
    async def generate(
        self,
        question: str,
        evidence: tuple[Evidence, ...],
        budget: Budget,
    ) -> str:
        raise ServiceError(ErrorCode.UNAVAILABLE)
