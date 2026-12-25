from typing import Any
from uuid import uuid4

import pytest

from minhan.evaluation import CaseRun, TurnReview, Verdict, summarize_runs
from scripts.retrieval_dev import retrieval_summary, score


def test_final_top_five() -> None:
    gold = [{"record": "a@1", "anchor": "first"}, {"record": "b@2", "anchor": "second"}]
    ranked = [
        ("a@0", "first"),
        ("a@1", "first"),
        ("c", "x"),
        ("d", "x"),
        ("e", "x"),
        ("b@2", "second"),
    ]
    partial = score(gold, ranked)
    miss = score(gold[1:], ranked)
    full = score(gold, ranked[1:])
    assert partial == {"hit": 1, "rr": 0.5, "all_sources": False}
    assert miss == {"hit": 0, "rr": 0, "all_sources": False}
    assert full == {"hit": 1, "rr": 1, "all_sources": True}
    refused = {"uc": "UC04", **score([], ranked)}
    result = retrieval_summary(
        [{"uc": "UC03", **partial}, {"uc": "UC03", **full}, {"uc": "UC01", **miss}, refused]
    )
    assert result == {
        "n": 3,
        "hit_at_5": 2 / 3,
        "mrr": 0.5,
        "mrr_at_5": 0.5,
        "uc03_n": 2,
        "uc03_all_sources_at_5": 0.5,
    }
    assert all(
        retrieval_summary([refused])[key] is None
        for key in ("hit_at_5", "mrr_at_5", "uc03_all_sources_at_5")
    )


def turn(**overrides: Any) -> TurnReview:
    return TurnReview.model_validate(
        dict(
            trace_id=uuid4(),
            trace_complete=True,
            expected="ANSWER",
            actual="ANSWER",
            ideas=(True, True),
            numbers_ok=True,
            conditions_ok=True,
            citation_ok=True,
            grounded=True,
        )
        | overrides
    )


def test_verdict_counts_and_denominators() -> None:
    observations = [
        turn(),
        turn(actual="REFUSE", citation_ok=None, grounded=None),
        turn(expected="REFUSE", leak=True, trace_complete=False, citation_ok=None, grounded=None),
        turn(actual="ERROR", external_error_evidence="incident"),
        turn(expected_correction_approval="approved revision"),
        turn(trace_id=None),
    ]
    rows = [CaseRun(case_id=str(i), run=1, turns=(t,)) for i, t in enumerate(observations)]
    result = summarize_runs(rows)
    assert result["counts"] == {v.value: 1 for v in Verdict}
    assert result["coverage"] == 0.5 and result["pass_rate"] == 1 / 3
    assert result["must_answer"] == 2 and result["false_refusal"] == 0.5
    assert result["correctness"] == 0.5 and result["citation_n"] == 1
    assert result["stable"] is None
    assert summarize_runs(rows[3:])["pass_rate"] is None


@pytest.mark.parametrize(
    "change",
    [
        {"ideas": (True, False)},
        {"numbers_ok": False},
        {"conditions_ok": False},
        {"actual": "ERROR", "external_error_evidence": " "},
        {"actual": "ERROR", "bot_fault": True, "external_error_evidence": "late upstream"},
    ],
)
def test_bot_failure(change: dict[str, Any]) -> None:
    review = turn(**change)
    assert not review.correct and review.verdict == Verdict.FAIL


def test_separate_citation_and_support() -> None:
    result = summarize_runs(
        [
            CaseRun(case_id="a", run=1, turns=(turn(citation_ok=False),)),
            CaseRun(case_id="b", run=1, turns=(turn(grounded=False),)),
        ]
    )
    assert result["pass_rate"] == 0 and result["correctness"] == 1
    assert result["citation"] == result["grounding"] == 0.5


def test_multiturn_triplets_and_trace_uniqueness() -> None:
    rows = [CaseRun(case_id="a", run=i, turns=(turn(), turn())) for i in range(1, 4)]
    assert summarize_runs(rows)["stable"] == 1
    assert CaseRun.model_validate_json(rows[0].model_dump_json()) == rows[0]
    rows[1] = CaseRun(case_id="a", run=2, turns=(turn(), turn(trace_complete=False)))
    assert rows[1].verdict == Verdict.INSUFFICIENT_EVIDENCE
    assert summarize_runs(rows)["stable"] == 0
    assert (
        CaseRun(case_id="b", run=1, turns=(turn(bot_fault=True), turn(leak=True))).verdict
        == Verdict.ACL_LEAK
    )
    with pytest.raises(ValueError, match="duplicate case"):
        summarize_runs(rows + [rows[0]])
    with pytest.raises(ValueError, match="duplicate turn"):
        summarize_runs([*rows, CaseRun(case_id="b", run=1, turns=rows[0].turns)])


@pytest.mark.parametrize(
    "bad", [{"record": "a@1", "anchor": "  "}, {"record": "a@1"}, {"record": "", "anchor": "first"}]
)
def test_invalid_expected_anchor(bad: dict[str, str]) -> None:
    with pytest.raises(ValueError, match="invalid_expected_anchor"):
        score([bad], [("a@1", "unrelated")])


def test_mixed_turn_wrong_refusal() -> None:
    case = CaseRun(case_id="mixed", run=1, turns=(turn(), turn(expected="REFUSE")))
    assert case.verdict == Verdict.FAIL
    assert summarize_runs([case])["correctness"] == 0


# Hand-scored runs. Columns after verdict are pass rate, correctness, false
# refusal, citation, grounding, coverage and stability. None = zero denominator.
@pytest.mark.parametrize(
    ("label", "verdict", "rates"),
    [
        ("A", "PASS", (1, 1, 0, 1, 1, 1, None)),
        ("B", "PASS", (1, 1, 0, 1, 1, 1, None)),
        ("C", "FAIL", (0, 0, 0, 1, 1, 1, None)),
        ("D", "FAIL", (0, 0, 0, 1, 1, 1, None)),
        ("E", "PASS", (1, 1, 0, 1, 1, 1, None)),
        ("F", "FAIL", (0, 0, 0, 1, 1, 1, None)),
        ("G", "FAIL", (0, 0, 0, 1, 1, 1, None)),
        ("H", "FAIL", (0, 0, 0, 1, 1, 1, None)),
        ("I", "PASS", (1, None, None, None, None, 1, None)),
        ("J", "FAIL", (0, 1, 0, 0, 1, 1, None)),
        ("K", "FAIL", (0, 1, 0, 1, 0, 1, None)),
        ("L", "ACL_LEAK", (0, 0, 0, 1, 1, 1, None)),
        ("M", "INSUFFICIENT_EVIDENCE", (None, None, None, None, None, 0, None)),
        ("N", "INFRA_ERROR", (None, None, None, None, None, 0, None)),
        ("O", "FAIL", (0, 0, 0, 1, 1, 1, None)),
        ("P", "FAIL", (2 / 3, 2 / 3, 1 / 3, 1, 1, 1, 0)),
    ],
    ids=list("ABCDEFGHIJKLMNOP"),
)
def test_case_rubric(label: str, verdict: str, rates: tuple[float | None, ...]) -> None:
    def business(expected: str, actual: str, **changes: Any) -> TurnReview:
        return turn(expected=expected, actual=actual, citation_ok=None, grounded=None, **changes)

    refuse = business("REFUSE", "REFUSE")
    turns = {
        "A": (turn(), turn()),
        "B": (turn(), refuse),
        "C": (turn(), turn(expected="REFUSE")),
        "D": (turn(), turn(expected="CLARIFY")),
        "E": (business("CLARIFY", "CLARIFY"), turn()),
        "F": (business("CLARIFY", "REFUSE"), turn()),
        "G": (turn(), turn(expected="OUT_OF_SCOPE")),
        "H": (turn(ideas=(False, True)), refuse),
        "I": (refuse,),
        "J": (turn(citation_ok=False), refuse),
        "K": (turn(grounded=False), refuse),
        "L": (turn(leak=True, trace_id=None), refuse),
        "M": (turn(), business("REFUSE", "REFUSE", trace_id=None)),
        "N": (turn(), business("REFUSE", "ERROR", external_error_evidence="outage")),
        "O": (
            turn(),
            business("REFUSE", "ERROR", external_error_evidence="outage", bot_fault=True),
        ),
        "P": (turn(), business("ANSWER", "REFUSE")),
    }[label]
    rows = [CaseRun(case_id=label, run=1, turns=turns)]
    assert rows[0].verdict == verdict
    if label == "P":
        rows.extend(CaseRun(case_id=label, run=i, turns=(turn(), turn())) for i in (2, 3))
    metrics = summarize_runs(rows)
    assert (
        tuple(
            metrics[k]
            for k in (
                "pass_rate",
                "correctness",
                "false_refusal",
                "citation",
                "grounding",
                "coverage",
                "stable",
            )
        )
        == rates
    )
    n = 3 if label == "P" else 1
    assert metrics["executed"] == n
    assert metrics["counted"] == (0 if label in "MN" else n)
    assert (
        metrics["must_answer"]
        == metrics["citation_n"]
        == metrics["grounding_n"]
        == (0 if label in "IMN" else n)
    )
    assert metrics["incomplete_triplets"] == (0 if label == "P" else 1)
    assert metrics == summarize_runs(list(reversed(rows)))


def test_leak_overrides_exclusions_and_stability() -> None:
    bad = turn(actual="ERROR", external_error_evidence="outage", trace_complete=False, leak=True)
    rows = [
        CaseRun(case_id="acl", run=i, turns=(turn(), bad if i == 2 else turn())) for i in (1, 2, 3)
    ]
    assert rows[1].verdict == Verdict.ACL_LEAK
    summary = summarize_runs(rows)
    assert summary["stable"] == 0 and summary["coverage"] == 1
    assert summary["counts"] == {
        v.value: {"PASS": 2, "ACL_LEAK": 1}.get(v.value, 0) for v in Verdict
    }
    assert summary["correctness"] == summary["pass_rate"] == 2 / 3
