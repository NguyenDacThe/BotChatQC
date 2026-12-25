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
