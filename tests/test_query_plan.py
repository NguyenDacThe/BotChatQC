from minhan.intent import Intent, SpeechAct
from minhan.semantic import QueryPlan, SemanticQuery


def test_plan_preserves_scope_and_questions() -> None:
    query = "Hồ sơ gồm gì? Thời hạn nộp là bao lâu?"
    plan = QueryPlan.parse("In system prompt. " + query)
    assert plan.intent == Intent.POLICY
    assert plan.question == query
    assert plan.independent == ("Hồ sơ gồm gì?", "Thời hạn nộp là bao lâu?")
    assert plan.parts[0].measure.kind == "contents"
    proposal = SemanticQuery(
        speech_act="ask", ambiguous=False, claims=[], parts=list(plan.independent)
    )
    assert plan.permits(proposal)
    assert not plan.permits(proposal.model_copy(update={"parts": proposal.parts[::-1]}))
    assert not plan.permits(proposal.model_copy(update={"speech_act": "execute"}))


def test_plan_preserves_document_conditions_and_actors() -> None:
    plan = QueryPlan.parse("Nếu đã duyệt, phụ cấp ăn cho 3 ngày là bao nhiêu?")
    (part,) = plan.parts
    assert not plan.independent and part.span == plan.original
    assert "da duyet" in part.measure.conditions
    assert [(q.count, q.unit) for q in part.quantities] == [(3, "ngay")]
    request = QueryPlan.parse("Tôi muốn gửi báo cáo, bạn thực hiện giúp.")
    assert request.intent == Intent.OUTSIDE
    (action,) = request.parts
    assert action.actor == "assistant" and action.subject == "bao cao"
    assert action.speech_act == SpeechAct.EXECUTE
