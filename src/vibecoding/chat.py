from dataclasses import dataclass
from uuid import UUID

from pydantic import BaseModel, ValidationError

from vibecoding.domain import (
    NEUTRAL_REFUSAL,
    AnswerStatus,
    AuthorizedScope,
    ErrorCode,
    Principal,
    RetrievalPort,
    ServiceError,
)
from vibecoding.llm import Budget, Candidate, ModelPort, VerifierPort
from vibecoding.security import Repository


class Citation(BaseModel):
    citation_id: UUID
    doc_id: str
    version_id: UUID


class ChatReply(BaseModel):
    request_id: UUID
    status: AnswerStatus
    answer: str
    citations: list[Citation]
    profile_id: str


@dataclass(frozen=True)
class FixturePipeline:
    retrieval: RetrievalPort
    model: ModelPort
    verifier: VerifierPort
    budget: Budget

    async def answer(
        self,
        repo: Repository,
        token_hash: str,
        principal: Principal,
        question: str,
        request_id: UUID,
        profile_id: str,
    ) -> ChatReply:
        scope = await repo.scope(token_hash, principal)
        if scope is None:
            await self._check(repo, token_hash, principal, None)
            return ChatReply(
                request_id=request_id,
                status="not_found",
                answer=NEUTRAL_REFUSAL,
                citations=[],
                profile_id=profile_id,
            )
        evidence = await self.retrieval.retrieve(question, scope)
        if len({item.chunk_id for item in evidence}) != len(evidence) or any(
            item.mapping not in scope.mappings for item in evidence
        ):
            raise ServiceError(ErrorCode.UNSAFE_RESPONSE)
        await self._check(repo, token_hash, principal, scope)
        if (
            not evidence
            or sum(len(item.excerpt) for item in evidence) > self.budget.max_context_chars
        ):
            return ChatReply(
                request_id=request_id,
                status="not_found",
                answer=NEUTRAL_REFUSAL,
                citations=[],
                profile_id=profile_id,
            )
        if self.budget.max_calls < 2:
            raise ServiceError(ErrorCode.UNAVAILABLE)
        raw = await self.model.generate(question, evidence, self.budget)
        if len(raw) > 16_000:
            raise ServiceError(ErrorCode.UNSAFE_RESPONSE)
        try:
            candidate = Candidate.model_validate_json(raw)
        except ValidationError:
            raise ServiceError(ErrorCode.UNSAFE_RESPONSE) from None
        by_id = {item.chunk_id: item for item in evidence}
        used_ids = {ref for claim in candidate.claims for ref in claim.evidence_ids}
        if not used_ids.issubset(by_id):
            raise ServiceError(ErrorCode.UNSAFE_RESPONSE)
        await self._check(repo, token_hash, principal, scope)
        if candidate.claims:
            result = await self.verifier.verify(question, candidate, evidence, self.budget)
            if result.supported != (True,) * len(candidate.claims):
                return await self._refuse(
                    repo, token_hash, principal, scope, request_id, profile_id
                )
        await self._check(repo, token_hash, principal, scope)
        if not candidate.claims:
            return ChatReply(
                request_id=request_id,
                status="not_found",
                answer=NEUTRAL_REFUSAL,
                citations=[],
                profile_id=profile_id,
            )
        # This test flow has no persisted citation route. IDs are derived per request.
        from uuid import uuid5

        return ChatReply(
            request_id=request_id,
            status=candidate.status,
            profile_id=profile_id,
            answer=" ".join(claim.text for claim in candidate.claims),
            citations=[
                Citation(
                    citation_id=uuid5(request_id, item.chunk_id),
                    doc_id=item.mapping.logical_id,
                    version_id=item.mapping.version_id,
                )
                for item in evidence
                if item.chunk_id in used_ids
            ],
        )

    async def _refuse(
        self,
        repo: Repository,
        token_hash: str,
        principal: Principal,
        scope: AuthorizedScope,
        request_id: UUID,
        profile_id: str,
    ) -> ChatReply:
        await self._check(repo, token_hash, principal, scope)
        return ChatReply(
            request_id=request_id,
            status="not_found",
            answer=NEUTRAL_REFUSAL,
            citations=[],
            profile_id=profile_id,
        )

    @staticmethod
    async def _check(
        repo: Repository,
        token_hash: str,
        principal: Principal,
        scope: AuthorizedScope | None,
    ) -> None:
        if (
            await repo.principal(token_hash) != principal
            or await repo.scope(token_hash, principal) != scope
        ):
            raise ServiceError(ErrorCode.STALE_SCOPE)
