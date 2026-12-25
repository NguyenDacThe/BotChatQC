"""One untrusted extraction. Only server-bound Claim instances can be rendered."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from minhan.applicability import Status
from minhan.facts import Claim, Kind
from minhan.intent import folded
from minhan.temporal import Schedule, activity, contains_measure


class EvidenceClaim(BaseModel):
    # (ref, rule) addresses the complete assertion, including its qualifiers.
    # A model cannot supply a document ID, version, locator or citation.
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True, hide_input_in_errors=True)
    ref: int = Field(ge=0)
    rule: int = Field(ge=0)
    attribute: Kind
    quote: str = Field(min_length=1, max_length=256, repr=False)
    value: str = Field(max_length=100)
    unit: str = Field(max_length=48)
    period: str = Field(max_length=20)
    applicability: Status
    negative: bool
    conditional: bool

    def agrees(self, claim: Claim) -> bool:
        proof = claim.evidence
        return (
            self.rule == claim.rule
            and bool(self.quote.strip())
            and self.quote in claim.predicate_span
            and claim.predicate_span in claim.source_unit
            and self.attribute == proof.kind
            and self.value == (proof.value if proof.unit else "")
            and self.unit == proof.unit
            and self.period == proof.period
            and self.applicability == proof.status
            and self.negative == proof.negative
            and self.conditional == proof.conditional
            and contains_measure(self.quote, proof)
        )


class RequestedMeasure(BaseModel):
    """Question-side slots. No proposed answer, grants or retrieval scope."""

    model_config = EvidenceClaim.model_config
    subject: str = Field(min_length=1, max_length=64)
    attribute: Literal["duration", "frequency", "clock", "weekday"]
    unit: Literal["gio", "phut", "lan", "clock", "weekday", ""]
    period: Literal["ngay", "tuan", "thang", ""]

    def anchored(self, q: str) -> Schedule | None:
        label = folded(self.subject)
        if not label or f" {label} " not in q:
            return None
        return Schedule(activity(label), Kind(self.attribute), self.unit, self.period)


class SemanticQuery(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True, hide_input_in_errors=True)
    speech_act: Literal["ask", "explain", "guide", "execute", "reject"]
    ambiguous: bool
    claims: list[EvidenceClaim] = Field(max_length=8)
    # Legacy recorded selectors lack query-side slots. Live schema requires
    # the array, empty for non-calendar questions.
    parts: list[str] = Field(default_factory=list, max_length=8, repr=False)
    requests: list[RequestedMeasure] = Field(default_factory=list, max_length=8)

    @property
    def indices(self) -> list[int]:
        return list(dict.fromkeys(c.ref for c in self.claims))

    def confirms(self, verified: dict[int, list[Claim]]) -> bool:
        if self.ambiguous or self.speech_act in {"execute", "reject"} or not verified:
            return False
        # Require a bijection. Two proposals about the same fact cannot
        # substitute for an omitted condition or a second requested attribute.
        remaining = [(i, c) for i, group in verified.items() for c in group]
        for proposal in self.claims:
            matches = [
                pair for pair in remaining if pair[0] == proposal.ref and proposal.agrees(pair[1])
            ]
            if len(matches) != 1:
                return False
            remaining.remove(matches[0])
        return not remaining
