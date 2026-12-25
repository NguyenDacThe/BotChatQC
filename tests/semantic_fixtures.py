"""Fixed provider doubles, independent of the grounding implementation."""

from minhan.applicability import Status
from minhan.facts import Kind
from minhan.intent import SpeechAct, independent_questions
from minhan.semantic import EvidenceClaim, PlanProposal, ProposedPart, SemanticQuery


def proposal(
    quote: str,
    attribute: str = "policy",
    value: str = "",
    unit: str = "",
    period: str = "",
    *,
    conditional: bool = False,
    negative: bool = False,
    ref: int = 0,
) -> EvidenceClaim:
    return EvidenceClaim(
        ref=ref,
        rule=0,
        attribute=Kind(attribute),
        quote=quote,
        value=value,
        unit=unit,
        period=period,
        applicability=Status.CURRENT,
        negative=negative,
        conditional=conditional,
    )


def selection(*items: EvidenceClaim) -> SemanticQuery:
    return SemanticQuery(speech_act="ask", ambiguous=False, claims=list(items))


def policy_plan(question: str) -> PlanProposal:
    """Replay the policy premise of existing retrieval and selector tests."""
    return PlanProposal(
        parts=[
            ProposedPart(
                span=span,
                intent="policy",
                speech_act=SpeechAct.ASK,
                actor="",
                action="",
                subject="",
                conditions=[],
                amounts=[],
                dependent=False,
                missing="",
            )
            for span in independent_questions(question) or (question.strip(),)
        ]
    )


async def replay_policy(_settings: object, question: str) -> PlanProposal:
    return policy_plan(question)
