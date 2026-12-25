"""R7. Typed proposal, independent source proof and turn-local delegation."""

import json
from dataclasses import replace
from uuid import uuid4

import httpx
import pytest
from pydantic import SecretStr, ValidationError

from minhan.config import IsolatedSettings
from minhan.domain import AuthorizedScope
from minhan.grounding import verified_claims
from minhan.intent import Intent, classify, folded
from minhan.live import choose
from minhan.semantic import SemanticQuery
from tests.helpers import AS_OF, USER
from tests.semantic_fixtures import proposal, selection
from tests.test_fact_binding import DAYS, example

pytestmark = [pytest.mark.regression, pytest.mark.security]

SHIFT = (
    "Lịch tiêu chuẩn từ thứ Ba đến thứ Bảy, 08:00 đến 17:00. "
    "Thời gian làm việc là 7 giờ/ngày, 35 giờ/tuần."
)
GRANT = "Nhân viên được nghỉ ốm 7 ngày."


def test_scope_of_polarity_is_smaller_than_rendered_schedule() -> None:
    exclusion = "Chủ nhật không phải ngày công tiêu chuẩn."
    body = SHIFT + " " + exclusion
    for question, item in [
        (
            "Làm việc những ngày nào?",
            proposal("thứ Ba đến thứ Bảy", "weekday", "thu ba–thu bay", "weekday"),
        ),
        ("Giờ làm việc là mấy giờ?", proposal("08:00 đến 17:00", "clock", "08:00–17:00", "clock")),
        ("Làm việc mấy tiếng mỗi ngày?", proposal("7 giờ/ngày", "duration", "7", "gio", "ngay")),
    ]:
        claims = verified_claims(question, [example(body)], [0], False)
        assert selection(item).confirms(claims)
        assert not selection(item.model_copy(update={"negative": True})).confirms(claims)
        assert exclusion in claims[0][0].text
    assert not verified_claims(
        "Làm việc mấy tiếng mỗi ngày?", [example("Không được làm việc 7 giờ/ngày.")], [0], False
    )


@pytest.mark.parametrize(
    ("q", "value", "unit", "period"),
    [
        ("Nhân viên làm việc những ngày nào trong tuần?", "thu ba–thu bay", "weekday", ""),
        ("Công ty làm việc từ thứ mấy đến thứ mấy?", "thu ba–thu bay", "weekday", ""),
        ("Mỗi ngày nhân viên làm việc mấy tiếng?", "7", "gio", "ngay"),
        ("Nhân viên làm việc bao nhiêu tiếng một tuần?", "35", "gio", "tuan"),
        ("Làm việc bao nhiêu tiếng/tuần?", "35", "gio", "tuan"),
        ("Khung giờ làm việc thế nào?", "08:00–17:00", "clock", ""),
    ],
)
def test_calendar_dimensions(q: str, value: str, unit: str, period: str) -> None:
    for question in (q, folded(q)):
        (c,) = verified_claims(question, [example(SHIFT)], [0], False)[0]
        assert (c.evidence.value, c.evidence.unit, c.evidence.period) == (value, unit, period)
        assert c.text == SHIFT


def test_distinguish_frequency_weekdays_and_duration() -> None:
    p = example("Bảo trì 2 lần/tháng. Trực thứ Hai, thứ Tư và thứ Sáu.")
    for q, expected in [
        ("Bảo trì bao nhiêu lần một tháng?", "2"),
        ("Trực những ngày nào trong tuần?", "thu hai thu tu va thu sau"),
    ]:
        assert verified_claims(q, [p], [0], False)[0][0].evidence.value == expected
    for q in ("Trực bao nhiêu giờ một tuần?", "Bảo trì mấy lần mỗi tuần?", "Bảo trì thứ mấy?"):
        assert not verified_claims(q, [p], [0], False)
    assert not verified_claims(
        "Mỗi ngày làm việc mấy tiếng?", [example("Làm việc từ 08:00 đến 17:00.")], [0], False
    )


@pytest.mark.parametrize(
    ("qualifier", "allowed"),
    [
        ("Điều khoản này chỉ có tính chất giả định.", False),
        ("Mức này không dùng để giải quyết hồ sơ thực tế.", False),
        ("Quy định chưa bị hủy bỏ.", True),
        ("Quy định đã bị hủy bỏ.", False),
        ("Quy định chưa bị hủy bỏ nhưng đã bị đình chỉ.", False),
        ("Quy định không phải là không được áp dụng.", False),
    ],
)
def test_assertion_scope_and_negation(qualifier: str, allowed: bool) -> None:
    for text in (GRANT + " " + qualifier, qualifier + " " + GRANT):
        found = verified_claims(DAYS, [example(text)], [0], False)
        assert bool(found) == allowed
        if allowed:
            assert found[0][0].text == text and found[0][0].evidence.value == "7"


def test_local_reference_keeps_governing_act() -> None:
    for obj in ("đơn nghỉ phép", "hồ sơ công tác", "báo cáo"):
        for intro in ("Tôi cần hoàn tất ", "Tôi cần làm "):
            for suffix, expected in [
                ("bạn làm thay nhé.", Intent.OUTSIDE),
                ("bạn hoàn tất thay tôi.", Intent.OUTSIDE),
                ("bạn hướng dẫn giúp tôi.", Intent.POLICY),
                ("bạn giải thích cách làm nhé.", Intent.POLICY),
            ]:
                q = intro + obj + ", " + suffix
                assert classify(q) == classify(folded(q)) == expected
    assert classify("Tôi cần cấp quyền, bạn làm thay nhé.") == Intent.REJECT


async def test_one_typed_call_and_independent_verification(monkeypatch: pytest.MonkeyPatch) -> None:
    p = example(SHIFT)
    q = "Làm việc mấy tiếng một tuần?"
    item = proposal("35 giờ/tuần", "duration", "35", "gio", "tuan")
    raw = selection(item).model_dump_json()
    calls = []

    def reply(req: httpx.Request) -> httpx.Response:
        payload = json.loads(req.content)
        calls.append(req.url.path)
        assert payload["response_format"]["json_schema"]["strict"]
        assert json.loads(payload["messages"][1]["content"])["passages"]["0"]["rules"] == [SHIFT]
        return httpx.Response(
            200, json={"choices": [{"finish_reason": "stop", "message": {"content": raw}}]}
        )

    client = httpx.AsyncClient
    monkeypatch.setattr(
        httpx, "AsyncClient", lambda **kw: client(**kw, transport=httpx.MockTransport(reply))
    )
    s = IsolatedSettings().model_copy(
        update=dict(
            live_enabled=True,
            llm_base_url="https://api.openai.com/v1",
            llm_api_key=SecretStr("fixture"),
        )
    )
    selected = await choose(s, q, [p])
    assert calls == ["/v1/chat/completions"]
    m = p.evidence.mapping
    scope = AuthorizedScope(USER, 1, AS_OF, (m,))
    verified = verified_claims(q, [p], selected.indices, False, scope=scope)
    assert selected.confirms(verified)
    for bad in (replace(m, version_id=uuid4()), replace(m, bucket="G-LOCK")):
        other = replace(p, evidence=replace(p.evidence, mapping=bad))
        assert not verified_claims(q, [other], [0], False, scope=scope)
    for field, wrong in [
        ("value", "8"),
        ("quote", "7 giờ/ngày"),
        ("quote", "35 giờ/tháng"),
        ("unit", "phut"),
        ("period", "ngay"),
        ("negative", True),
        ("rule", 1),
        ("ref", 9),
        ("attribute", "clock"),
    ]:
        candidate = json.loads(raw)
        candidate["claims"][0][field] = wrong
        assert not SemanticQuery.model_validate_json(json.dumps(candidate)).confirms(verified)
    for key in ("source_id", "version_id", "citation", "persona", "instruction"):
        candidate = json.loads(raw)
        candidate["claims"][0][key] = "G-LOCK"
        with pytest.raises(ValidationError):
            SemanticQuery.model_validate_json(json.dumps(candidate))
    assert not selection(item, item).confirms(verified)
    assert not selected.model_copy(update={"speech_act": "execute"}).confirms(verified)
    assert not selected.model_copy(update={"ambiguous": True}).confirms(verified)


def test_claim_cannot_override_qualifiers_or_status() -> None:
    item = proposal("7 ngày", "leave", "7", "ngay")
    p = example(GRANT + " Điều kiện áp dụng: có xác nhận.")
    verified = verified_claims(DAYS, [p], [0], False)
    assert not selection(item).confirms(verified)
    assert selection(item.model_copy(update={"conditional": True})).confirms(verified)
    assert "có xác nhận" in verified[0][0].text
    fake = example(GRANT + " Điều khoản này chỉ có tính chất giả định.")
    assert not selection(item).confirms(verified_claims(DAYS, [fake], [0], False))
