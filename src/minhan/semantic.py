"""Bind untrusted planning and evidence proposals to caller and source text."""

from dataclasses import dataclass, replace
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from minhan.applicability import Status
from minhan.facts import Claim, Fact, Kind, fact, normalize, requested
from minhan.intent import (
    Intent,
    SpeechAct,
    classify,
    folded,
    independent_questions,
    plan_spans,
    preflight_question,
    requests,
)
from minhan.quantity import Calculation, Quantity, quantities
from minhan.tables import sum_request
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


class ProposedPart(BaseModel):
    """One complete request, including all dependent clauses and operands."""

    model_config = EvidenceClaim.model_config
    span: str = Field(min_length=1, max_length=4000, repr=False)
    intent: Literal["policy", "outside", "greeting", "reject"]
    speech_act: SpeechAct
    actor: str = Field(max_length=128)
    action: str = Field(max_length=128)
    subject: str = Field(max_length=256)
    conditions: list[str] = Field(max_length=8)
    amounts: list[str] = Field(max_length=8)
    dependent: bool
    missing: Literal["", "reference", "grade", "region", "seniority", "quantity", "condition"]


class PlanProposal(BaseModel):
    model_config = EvidenceClaim.model_config
    parts: list[ProposedPart] = Field(min_length=1, max_length=8)


@dataclass(frozen=True)
class QueryPart:
    span: str
    speech_act: SpeechAct
    actor: str
    action: str
    subject: str
    measure: Fact
    quantities: tuple[Quantity, ...]
    start: int = 0
    end: int = 0
    conditions: tuple[str, ...] = ()
    dependent: bool = False
    missing: str = ""
    intent: Intent = Intent.POLICY

    def binds(self, calculation: Calculation) -> bool:
        supplied = [
            (o.quantity.count, o.quantity.unit) for o in calculation.operands if o.user_supplied
        ]
        requested_amounts = [
            (q.count, q.unit) for q in self.quantities if q.unit in {"ngay", "dem"}
        ]
        return supplied == requested_amounts

    @property
    def unresolved_reference(self) -> bool:
        # A deictic noun phrase can lack a referent independently of any
        # table. A proposed slot alone never establishes that ambiguity.
        words = folded(self.span).split()
        if not self.missing:
            return False
        subjects = ("khoan", "muc", "viec", "dieu", "quy dinh", "chinh sach", "thu tuc")
        return any(
            " ".join(words[:i]) in subjects and word in {"ay", "do", "nay"}
            for i, word in enumerate(words[:3])
        )

    @classmethod
    def parse(cls, span: str) -> "QueryPart":
        frames = requests(span)
        frame = frames[-1] if frames else None
        words = folded(span)
        normalized = normalize(span)
        measure = requested(normalized)
        # A per-period monetary sum asks for a total. Neither the
        # word "lưu" nor a count of days makes it a retention request.
        if total := sum_request(span):
            measure = fact(normalized, Kind.BENEFIT, "", "vnd")
            amounts = tuple(amount for _, amount in total.terms)
        else:
            amounts = quantities(span)
        act = frame.act if frame else SpeechAct.ASK
        if act != SpeechAct.EXECUTE:
            if any(label in words for label in ("huong dan", "thu tuc", "quy trinh", "chi cach")):
                act = SpeechAct.GUIDE
            elif "giai thich" in words or "cho biet" in words:
                act = SpeechAct.EXPLAIN
        return cls(
            span,
            act,
            frame.actor if frame else "caller",
            frame.action if frame else act.value,
            frame.business_object if frame else " ".join(sorted(measure.subjects)),
            measure,
            amounts,
        )


@dataclass(frozen=True)
class QueryPlan:
    """A projection of the caller's words. Never an authorization."""

    original: str
    question: str
    intent: Intent
    parts: tuple[QueryPart, ...]
    segments: tuple[QueryPart, ...] = ()

    @classmethod
    def parse(cls, original: str) -> "QueryPlan":
        question = preflight_question(original)
        intent = classify(question)
        # Conditions and shared operands stay in a single dependent group.
        spans = independent_questions(question) if intent == Intent.POLICY else ()
        parts = tuple(QueryPart.parse(p) for p in spans or (question,))
        if intent == Intent.POLICY and any(p.speech_act == SpeechAct.EXECUTE for p in parts):
            intent = Intent.OUTSIDE
        return cls(original, question, intent, parts)

    @classmethod
    def bind(cls, question: str, proposal: PlanProposal) -> "QueryPlan":
        """Only exact source slices can reach search. The proposal has no ACL fields."""
        actions = {
            i for i, item in enumerate(proposal.parts) if item.speech_act == SpeechAct.EXECUTE
        }
        offsets = plan_spans(question, [item.span for item in proposal.parts], actions)
        segments = []
        for item, (start, end) in zip(proposal.parts, offsets, strict=True):
            span = question[start:end]
            slots = [item.actor, item.action, item.subject, *item.conditions, *item.amounts]
            if any(value not in span for value in slots) or any(
                not value.strip() for value in item.conditions + item.amounts
            ):
                raise ValueError("invented slot")
            part = QueryPart.parse(span)
            if item.amounts and item.amounts != [q.span for q in part.quantities]:
                raise ValueError("unbound amounts")
            intent = {
                "policy": Intent.POLICY,
                "outside": Intent.OUTSIDE,
                "greeting": Intent.GREETING,
                "reject": Intent.REJECT,
            }[item.intent]
            if item.speech_act == SpeechAct.EXECUTE and intent != Intent.REJECT:
                intent = Intent.OUTSIDE
            if classify(span) == Intent.REJECT:
                raise ValueError("unsafe segment")
            segments.append(
                replace(
                    part,
                    start=start,
                    end=end,
                    actor=item.actor,
                    action=item.action,
                    subject=item.subject,
                    speech_act=item.speech_act,
                    intent=intent,
                    conditions=tuple(item.conditions),
                    dependent=item.dependent,
                    missing=item.missing,
                )
            )
        keep = tuple(p for p in segments if p.intent == Intent.POLICY)
        if keep:
            # A dropped fragment at a weak boundary could be a qualification
            # of the adjacent request. Never turn it into an unconditional claim.
            for i, segment in enumerate(segments):
                if segment.intent == Intent.POLICY:
                    continue
                separate = (i == 0 or segments[i - 1].span.endswith((".", "?", "!", ";"))) and (
                    i == len(segments) - 1 or segment.span.endswith((".", "?", "!", ";"))
                )
                if not separate and (
                    segment.dependent
                    or segment.conditions
                    or segment.quantities
                    or segment.measure.negative
                    or segment.measure.conditions
                    or any(c.isdecimal() for c in segment.span)
                ):
                    raise ValueError("detached condition")
            projected = question if len(keep) == len(segments) else " ".join(p.span for p in keep)
            if classify(projected) in (Intent.REJECT, Intent.OUTSIDE, Intent.GREETING):
                raise ValueError("conflicting projection")
            return cls(question, projected, Intent.POLICY, keep, tuple(segments))
        intents = {p.intent for p in segments}
        decision = next(i for i in (Intent.REJECT, Intent.OUTSIDE, Intent.GREETING) if i in intents)
        return cls(question, "", decision, (), tuple(segments))

    @property
    def independent(self) -> tuple[str, ...]:
        # A shared premise or unresolved reference cannot become a partial answer
        # just because the planner emitted several spans. Allow a dependent
        # calculation as one *complete* independent question.
        if len(self.parts) < 2 or any(p.unresolved_reference for p in self.parts):
            return ()
        spans = tuple(part.span for part in self.parts)
        if any(p.dependent for p in self.parts) and independent_questions(self.question) != spans:
            return ()
        return spans

    def binds(self, calculation: Calculation) -> bool:
        if self.independent or self.intent != Intent.POLICY:
            return False
        return self.parts[0].binds(calculation)

    def permits(self, proposal: SemanticQuery) -> bool:
        # A proposal may abstain. It cannot add an intent, detach a
        # condition, silently drop a part, or reorder a shared reference.
        if self.intent != Intent.POLICY or proposal.speech_act in ("execute", "reject"):
            return False
        return (
            not proposal.parts or tuple(part.strip() for part in proposal.parts) == self.independent
        )
