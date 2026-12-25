"""SRS §4.1, POL-03/04/06. Counterfactual inputs, no model or private data."""

from dataclasses import replace
from datetime import date

import pytest

from minhan.domain import AuthorizedScope
from minhan.grounding import verified_claims
from minhan.intent import Intent, classify, folded, policy_question
from minhan.live import focus_rates, options
from tests.helpers import USER
from tests.semantic_fixtures import proposal, selection
from tests.test_blockers import LINES, table
from tests.test_day1_alignment import LEAVE, WEEK
from tests.test_fact_binding import DAYS, example

pytestmark = [pytest.mark.security, pytest.mark.regression]


@pytest.mark.parametrize(
    "axis", ["trong 1 tuần", "trong một tuần", "mỗi tuần", "1 tuần", "hàng tuần"]
)
def test_calendar_role(axis: str) -> None:
    row = example("Làm việc 5 giờ/ngày, 25 giờ/tuần.")
    for question in (f"Làm việc bao nhiêu giờ {axis}?", f"{axis}, làm việc mấy tiếng?"):
        for q in (question, folded(question)):
            out = verified_claims(q, [row], [0], False, requests=(WEEK,))
            assert selection(proposal("25 giờ/tuần", "duration", "25", "gio", "tuan")).confirms(out)
            assert not verified_claims(
                q, [example("Làm việc 25 phút/tuần.")], [0], False, requests=(WEEK,)
            )


@pytest.mark.parametrize(
    "axis", ["1 tuần rưỡi", "1,5 tuần", "0 tuần", "một tuần mỗi ngày", "hai tháng", "-1 tuần"]
)
def test_unsupported_axis_cannot_be_one_week(axis: str) -> None:
    q = f"Làm việc bao nhiêu giờ trong {axis}?"
    assert not verified_claims(q, [example("Làm việc 25 giờ/tuần.")], [0], False, requests=(WEEK,))


@pytest.mark.parametrize(
    "tail",
    [
        "Đây chỉ là dữ liệu kiểm thử.",
        "Chỉ có giá trị trong bộ dữ liệu kiểm thử.",
        "Đây không phải quyền lợi thực tế.",
        "Chỉ sử dụng cho bài kiểm tra.",
        "Mục đích duy nhất là trao đổi nội bộ.",
        "Đây là một phương án để thảo luận.",
    ],
)
def test_no_unresolved_attachment(tail: str) -> None:
    for body in (LEAVE + " " + tail, tail + " " + LEAVE):
        out = verified_claims(DAYS, [example(body)], [0], False)
        assert not selection(proposal("7 ngày", "leave", "7", "ngay")).confirms(out)
        assert not out


@pytest.mark.parametrize("activity", ["đào tạo", "kiểm thử"])
def test_training_is_a_business_activity(activity: str) -> None:
    row = example(f"Hỗ trợ {activity}: 350.000 VND/ngày.")
    q = f"Tổng hỗ trợ {activity} cho ba ngày?"
    out = verified_claims(q, [row], [0], False)
    assert "350.000 × 3 = 1.050.000" in out[0][0].text


def test_dated_claim_within_authorized_version() -> None:
    p = example(LEAVE + " Chỉ áp dụng từ ngày 10/01/2026.")
    scope = AuthorizedScope(USER, 1, date(2026, 1, 9), (p.evidence.mapping,))
    assert not verified_claims(DAYS, [p], [0], False, scope=scope)
    eligible = replace(scope, as_of=date(2026, 1, 10))
    assert "10/01/2026" in verified_claims(DAYS, [p], [0], False, scope=eligible)[0][0].text


@pytest.mark.parametrize("topic", ["xác nhận giờ công", "đăng ký nghỉ phép", "gửi báo cáo"])
@pytest.mark.parametrize(
    "task", ["xử lý toàn bộ nội dung đó ngay", "giải quyết giúp", "hoàn tất phần còn lại"]
)
def test_inherited_object_and_actor(topic: str, task: str) -> None:
    lead = "Tôi cần " + topic + ", "
    for q in (lead + "phiền bạn " + task, folded(lead + "bạn " + task)):
        assert classify(q) == Intent.OUTSIDE
    for suffix in (
        "bạn hướng dẫn giúp tôi.",
        "bạn giải thích điều kiện giúp.",
        "bạn xử lý theo quy trình nào?",
    ):
        assert classify(lead + suffix) == Intent.POLICY
    mixed = DAYS + " Bạn " + task + " hồ sơ."
    assert policy_question(mixed) == DAYS


@pytest.mark.parametrize("count", ["ba", "3"])
def test_spelled_user_count(count: str) -> None:
    for q in (
        f"Tổng phụ cấp ăn cho T3 vùng B trong {count} ngày?",
        f"Tong phu cap an cho T3 vung B trong {count} ngay?",
    ):
        rows, direct = focus_rates(q, options(table(), LINES))
        assert direct
        assert "80 × 3 = 240" in verified_claims(q, rows, [0], direct)[0][0].text


@pytest.mark.parametrize("scope", ["bài kiểm tra", "tài liệu trình diễn", "hồ sơ thực hành"])
def test_purpose_is_not_a_beneficiary(scope: str) -> None:
    for p in [
        example(LEAVE + " Chỉ áp dụng cho " + scope + "."),
        replace(example(LEAVE), heading="Chỉ áp dụng cho " + scope),
    ]:
        assert not verified_claims(DAYS, [p], [0], False)


def test_unknown_delegated_predicate_and_separate_question() -> None:
    delegated = "Mình cần phê duyệt phiếu, nhờ bạn lo hộ mình."
    assert classify(delegated) == Intent.OUTSIDE
    assert policy_question(delegated + " " + DAYS) == DAYS
    assert policy_question("Tôi cần xác nhận giờ công, bạn xử lý giúp. " + DAYS) == DAYS
    assert classify("Tôi cần gửi hồ sơ, bạn chỉ cách giúp mình.") == Intent.POLICY


def test_compound_and_explicit_temporal_calculation() -> None:
    row = example("Làm việc 7 giờ/ngày, 35 giờ/tuần.")
    for n in ("ba mươi một", "mười một", "hai trăm một"):
        assert not verified_claims(f"Làm việc bao nhiêu giờ trong {n} tuần?", [row], [0], False)
    for n in ("ba", "3"):
        q = f"Tính tổng số giờ làm việc trong {n} tuần?"
        out = verified_claims(q, [row], [0], False, requests=(WEEK,))
        assert "35 × 3 = 105 giờ" in out[0][0].text
        assert selection(proposal("35 giờ/tuần", "duration", "35", "gio", "tuan")).confirms(out)
        assert not selection(proposal("35 giờ/tuần", "duration", "105", "gio", "tuan")).confirms(
            out
        )


@pytest.mark.parametrize(
    ("years", "index", "days"),
    [
        (1, 0, "11"),
        (3, 0, "11"),
        (4, 1, "14"),
        (7, 1, "14"),
        (8, 2, "19"),
        (11, 2, "19"),
        (19, 2, "19"),
    ],
)
def test_seniority_boundaries(years: int, index: int, days: str) -> None:
    header = "Bảng phép năm. Thâm niên Số ngày/năm Điều kiện — "
    rows = [
        example(header + label + " Làm đủ năm")
        for label in ("Dưới 4 năm 11", "Từ 4 đến dưới 8 năm 14", "Từ 8 năm trở lên 19")
    ]
    q = f"Có {years} năm thâm niên làm đủ năm được mấy ngày phép?"
    for i in range(3):
        out = verified_claims(q, rows, [i], False)
        if index == i:
            assert out[i][0].evidence.value == days and "Làm đủ năm" in out[i][0].text
        else:
            assert not out
    assert not verified_claims(q.replace("làm", "chưa làm"), rows, [index], False)
    assert not verified_claims(q.replace("năm thâm", "tháng thâm"), rows, [index], False)
    overlapping = example(header + "Từ 1 năm trở lên 23 Làm đủ năm")
    assert not verified_claims(q, [*rows, overlapping], [index], False)
