"""Fixed provider doubles, independent of the grounding implementation."""

from minhan.applicability import Status
from minhan.facts import Kind
from minhan.semantic import EvidenceClaim, SemanticQuery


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
