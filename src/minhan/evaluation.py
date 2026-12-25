from collections import Counter
from enum import StrEnum
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class SmokeCase(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    case_id: str
    observed_http_status: int
    expected_http_status: int


class SmokeReport(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    split: Literal["synthetic_smoke"] = "synthetic_smoke"
    planned: int
    executed: int
    passed: int
    failed: int
    missing: int
    case_results: list[SmokeCase] = Field(default_factory=list)
    hit_at_5: None = None
    mrr: None = None
    correctness: None = None
    hallucination: None = None
    latency_ms: None = None
    cost_usd: None = None
    judge_agreement: None = None


class Verdict(StrEnum):
    PASS = "PASS"  # noqa: S105 - SRS verdict label
    FAIL = "FAIL"
    ACL_LEAK = "ACL_LEAK"
    INFRA_ERROR = "INFRA_ERROR"
    EXPECTED_WRONG = "EXPECTED_WRONG"
    INSUFFICIENT_EVIDENCE = "INSUFFICIENT_EVIDENCE"


class TurnReview(BaseModel):
    """Offline reviewer input. No raw evidence or answers are stored here."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    trace_id: UUID | None
    trace_complete: bool
    expected: Literal["ANSWER", "REFUSE", "CLARIFY", "OUT_OF_SCOPE"]
    actual: Literal["ANSWER", "REFUSE", "CLARIFY", "OUT_OF_SCOPE", "ERROR"]
    # One assessment per expected idea, including missing ideas as False.
    ideas: tuple[bool, ...] = Field(min_length=1)
    numbers_ok: bool
    conditions_ok: bool
    # None means inapplicable (e.g. greeting), not missing evidence.
    citation_ok: bool | None
    grounded: bool | None
    leak: bool = False
    bot_fault: bool = False
    external_error_evidence: str | None = None
    expected_correction_approval: str | None = None

    @property
    def correct(self) -> bool:
        return (
            self.actual == self.expected
            and all(self.ideas)
            and self.numbers_ok
            and self.conditions_ok
            and not self.bot_fault
        )

    @property
    def verdict(self) -> Verdict:
        if self.leak:
            return Verdict.ACL_LEAK
        if self.bot_fault:
            return Verdict.FAIL
        if (self.expected_correction_approval or "").strip():
            return Verdict.EXPECTED_WRONG
        if self.actual == "ERROR" and (self.external_error_evidence or "").strip():
            return Verdict.INFRA_ERROR
        if not self.trace_id or not self.trace_complete:
            return Verdict.INSUFFICIENT_EVIDENCE
        if not self.correct or self.citation_ok is False or self.grounded is False:
            return Verdict.FAIL
        return Verdict.PASS


class CaseRun(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    case_id: str = Field(min_length=1)
    run: int = Field(ge=1, le=3)
    turns: tuple[TurnReview, ...] = Field(min_length=1)

    @property
    def verdict(self) -> Verdict:
        outcomes = {turn.verdict for turn in self.turns}
        # Never let a later exclusion conceal a demonstrated failure.
        for result in (
            Verdict.ACL_LEAK,
            Verdict.FAIL,
            Verdict.EXPECTED_WRONG,
            Verdict.INFRA_ERROR,
            Verdict.INSUFFICIENT_EVIDENCE,
        ):
            if result in outcomes:
                return result
        return Verdict.PASS


def _rate(values: list[bool]) -> float | None:
    return sum(values) / len(values) if values else None


def summarize_runs(runs: list[CaseRun]) -> dict[str, object]:
    """One observation per case/run. Report stability only for complete triplets."""
    seen: dict[str, set[int]] = {}
    traces: set[UUID] = set()
    counts: Counter[Verdict] = Counter()
    answers, refusals, citations, grounding = [], [], [], []
    for case in runs:
        repeats = seen.setdefault(case.case_id, set())
        if case.run in repeats:
            raise ValueError("duplicate case run")
        repeats.add(case.run)
        for turn in case.turns:
            if turn.trace_id:
                if turn.trace_id in traces:
                    raise ValueError("duplicate turn trace")
                traces.add(turn.trace_id)
        verdict = case.verdict
        counts[verdict] += 1
        if verdict not in (Verdict.PASS, Verdict.FAIL, Verdict.ACL_LEAK):
            continue
        required = [t for t in case.turns if t.expected == "ANSWER"]
        if required:
            # ANSWER defines eligibility. Every turn must meet its business rubric,
            # independently of the citation and grounding assessments.
            answers.append(all(t.correct and not t.leak for t in case.turns))
            refusals.append(any(t.actual == "REFUSE" for t in required))
        if any(t.citation_ok is not None for t in case.turns):
            citations.append(all(t.citation_ok is not False for t in case.turns))
        if any(t.grounded is not None for t in case.turns):
            grounding.append(all(t.grounded is not False for t in case.turns))

    counted = counts[Verdict.PASS] + counts[Verdict.FAIL] + counts[Verdict.ACL_LEAK]
    incomplete = sum(len(ids) != 3 for ids in seen.values())
    passes = Counter(c.case_id for c in runs if c.verdict == Verdict.PASS)
    return {
        "executed": len(runs),
        "counts": {v.value: counts[v] for v in Verdict},
        "counted": counted,
        "coverage": counted / len(runs) if runs else None,
        "pass_rate": counts[Verdict.PASS] / counted if counted else None,
        "must_answer": len(answers),
        "correctness": _rate(answers),
        "false_refusal": _rate(refusals),
        "citation_n": len(citations),
        "citation": _rate(citations),
        "grounding_n": len(grounding),
        "grounding": _rate(grounding),
        "incomplete_triplets": incomplete,
        "stable": None if incomplete else _rate([passes[key] == 3 for key in seen]),
    }
