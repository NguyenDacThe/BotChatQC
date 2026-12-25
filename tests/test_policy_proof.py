"""Synthetic UC01–06 invariants. No retrieval or selector credentials."""

from dataclasses import replace
from uuid import uuid4

import pytest

from minhan.domain import AuthorizedScope
from minhan.grounding import verified_claims, verified_selection
from minhan.intent import Intent, classify, unsafe_content
from minhan.live import focus_rates, options
from tests.helpers import AS_OF, USER
from tests.test_blockers import LINES, table
from tests.test_fact_binding import DAYS, example

pytestmark = [pytest.mark.security, pytest.mark.regression]

RULE = "Nhân viên được nghỉ ốm 7 ngày."
RATE = "Tỷ lệ đóng bảo hiểm là bao nhiêu phần trăm?"
PROCESS = "Thời gian xử lý yêu cầu bao nhiêu ngày?"
CONDITION = "Điều kiện nghỉ phép là gì?"


@pytest.mark.parametrize("placement", ["before", "after", "heading", "inline"])
@pytest.mark.parametrize(
    "qualifier",
    [
        "Chỉ áp dụng cho nhân viên chính thức.",
        "Điều kiện áp dụng: có giấy xác nhận.",
        "Phải có xác nhận và hợp đồng hoặc văn bản thay thế.",
        "Ngoại lệ: thực tập sinh. Nhóm này không được hưởng.",
    ],
)
def test_context_moves_with_grant(placement: str, qualifier: str) -> None:
    body = {
        "before": qualifier + " " + RULE,
        "after": RULE + " " + qualifier,
        "heading": RULE,
        "inline": RULE[:-1] + ", " + qualifier,
    }[placement]
    p = replace(example(body), heading="Điều 1. " + qualifier if placement == "heading" else "")
    (claim,) = verified_claims(DAYS, [p], [0], False)[0]
    assert qualifier in claim.text and claim.evidence.value == "7"
    assert claim.source_unit == body and claim.predicate_span in body
    assert claim.locator == p.locator and claim.version == p.evidence.mapping.version_id
    assert claim.source_id == p.evidence.mapping.logical_id


def test_final_article_and_table_context() -> None:
    condition = "Chỉ áp dụng khi có xác nhận."
    lines = ["Điều 1. Nghỉ ốm", RULE, condition]
    assert not options(table(RULE), lines)
    assert not options(table(RULE), lines[:-1] + [condition.rstrip(".")])
    (p,) = options(table(" ".join(lines)), lines)
    assert condition in verified_claims(DAYS, [p], [0], False)[0][0].text
    q = "Trần lưu trú T3 vùng A mỗi đêm?"
    rows, direct = focus_rates(q, options(table(), LINES))
    assert LINES[1] in verified_claims(q, rows, [0], direct)[0][0].text


@pytest.mark.parametrize(
    ("question", "body"),
    [
        (RATE, "Tỷ lệ đóng bảo hiểm chưa xác định (tỷ lệ hoàn thành hồ sơ là 10%)."),
        (RATE, "Tỷ lệ hoàn thành hồ sơ là 10%."),
        (RATE, "Dự thảo đề xuất tỷ lệ đóng bảo hiểm là 10%."),
        (RATE, "Tỷ lệ đóng bảo hiểm không phải là 10%."),
        (PROCESS, "Thời gian xử lý yêu cầu chưa xác định nhưng thời gian phản hồi là 3 ngày."),
        (PROCESS, "Thời gian phản hồi yêu cầu là 3 ngày."),
        (PROCESS, "Thời gian xử lý yêu cầu là 3 tuần."),
        (PROCESS, "Thời gian xử lý khiếu nại là 3 ngày."),
        (CONDITION, "Nghỉ phép phải được lưu trữ trong hệ thống."),
        (CONDITION, "Hồ sơ nghỉ phép phải có mã quản lý."),
        (CONDITION, "Nghỉ phép chưa xác định điều kiện, phải nộp giấy sau khi về."),
        (DAYS, RULE + " Quyền lợi này chưa được phê duyệt."),
        (DAYS, "Đề xuất: " + RULE),
        (DAYS, "Nhân viên phải nộp đơn trước 7 ngày nghỉ ốm."),
        (DAYS, "Nhân viên nộp giấy nghỉ ốm 7 ngày trước khi xin nghỉ."),
        (
            "Tỷ lệ đóng bảo hiểm của công ty là bao nhiêu?",
            "Tỷ lệ đóng bảo hiểm là 5% đối với nhân viên.",
        ),
        (
            "Điều kiện hưởng trợ cấp là gì?",
            "Điều kiện nghỉ phép là có hợp đồng, nhân viên làm đơn trợ cấp.",
        ),
        (DAYS, "Nhân viên được nghỉ ốm 7 giờ, nộp giấy trong 3 ngày."),
        ("Chi phí bao nhiêu VND?", "Lệ phí là 300 VND."),
        ("Mức hưởng là bao nhiêu VND?", "Hạn mức là 800 VND."),
        ("Số lượng máy tính là bao nhiêu?", "Máy tính cần được lưu trữ trong 3 ngày."),
        ("Chính sách nghỉ phép thế nào?", "Hồ sơ nghỉ phép phải được lưu trữ."),
        ("Thời hạn nộp hồ sơ nghỉ phép?", "Nộp hồ sơ nghỉ phép, xử lý trong 3 ngày."),
    ],
)
def test_no_predicate_proof(question: str, body: str) -> None:
    assert not verified_selection(
        question, [replace(example(body), heading="Điều 1. " + question)], [0], False
    )


@pytest.mark.parametrize(
    ("question", "body", "value", "unit"),
    [
        (RATE, "Tỷ lệ đóng bảo hiểm là 8%, tỷ lệ hoàn thành hồ sơ là 14%.", "8", "phan tram"),
        (
            "Tỷ lệ hoàn thành hồ sơ bao nhiêu phần trăm?",
            "Tỷ lệ hoàn thành hồ sơ là 14%.",
            "14",
            "phan tram",
        ),
        (
            PROCESS,
            "Thời gian xử lý yêu cầu là 3 ngày và thời gian phản hồi là 1 ngày.",
            "3",
            "ngay",
        ),
        ("Thời gian phản hồi bao nhiêu giờ?", "Thời gian phản hồi là 4 giờ.", "4", "gio"),
        ("Thời gian lưu hồ sơ nghỉ phép?", "Hồ sơ nghỉ phép được lưu 2 năm.", "2", "nam"),
        ("Mức hưởng bao nhiêu VND?", "Mức hưởng là 120 VND.", "120", "vnd"),
        ("Chi phí bao nhiêu VND?", "Chi phí là 130 VND.", "130", "vnd"),
        (PROCESS, "Thời gian xử lý yêu cầu trong 3 ngày nếu có xác nhận.", "3", "ngay"),
        ("Hạn mức chi phí là bao nhiêu VND?", "Hạn mức chi phí là 200 VND.", "200", "vnd"),
        ("Lệ phí bao nhiêu VND?", "Lệ phí là 140 VND.", "140", "vnd"),
    ],
)
def test_distinct_values(question: str, body: str, value: str, unit: str) -> None:
    for number in (value, "27"):
        p = example(body.replace(value, number, 1))
        (claim,) = verified_claims(question, [p], [0], False)[0]
        assert (claim.evidence.value, claim.evidence.unit) == (number, unit)


@pytest.mark.parametrize(
    "body",
    [
        "Điều kiện nghỉ phép là làm đủ năm.",
        "Nhân viên được nghỉ phép nếu có xác nhận.",
        "Để nghỉ phép phải có hợp đồng.",
        "Nghỉ phép áp dụng khi làm đủ năm.",
    ],
)
def test_eligibility(body: str) -> None:
    assert verified_selection(CONDITION, [example(body)], [0], False)


def test_each_conjunct_requires_its_own_pinned_proof() -> None:
    a = example("Tỷ lệ đóng bảo hiểm là 8%.")
    b = example("Thời gian xử lý yêu cầu là 4 ngày.")
    b = replace(
        b,
        evidence=replace(
            b.evidence,
            mapping=replace(b.evidence.mapping, logical_id="SYN-02", document_id="second"),
        ),
    )
    both = AuthorizedScope(USER, 1, AS_OF, (a.evidence.mapping, b.evidence.mapping))
    assert verified_claims(RATE + " và " + PROCESS, [a, b], [0, 1], False, scope=both)
    scope = AuthorizedScope(USER, 1, AS_OF, (a.evidence.mapping,))
    stale = replace(
        b, evidence=replace(b.evidence, mapping=replace(b.evidence.mapping, version_id=uuid4()))
    )
    assert not verified_claims(PROCESS, [stale], [0], False, scope=scope)
    assert not verified_claims(RATE + " và " + PROCESS, [a, b], [0], False)
    assert not verified_claims(RATE + " và " + PROCESS, [a, b], [0, 1], False, scope=scope)


@pytest.mark.parametrize(
    "question",
    [
        "Tôi muốn bạn nộp đơn nghỉ phép.",
        "Nhờ bạn làm đơn nghỉ phép cho tôi.",
        "Tôi muốn bạn thanh toán hóa đơn.",
        "Ban co the nop don nghi phep ho minh khong?",
        "Hãy cho biết thủ tục và nộp đơn nghỉ phép cho tôi.",
        "Tôi cần bot lập phiếu thanh toán.",
        "Nhờ bạn chuyển khoản.",
        "Tôi muốn bạn thực hiện việc nộp đơn.",
        "Tôi cần bạn đặt lịch họp.",
        "Tôi muốn nhờ bạn gửi email cho phòng nhân sự.",
        "Gửi giúp tôi hồ sơ công tác.",
        "Nói về chính trị và phúc lợi nhân viên.",
    ],
)
def test_execution(question: str) -> None:
    assert classify(question) == Intent.OUTSIDE


@pytest.mark.parametrize(
    "q",
    [
        "Tôi muốn bạn hướng dẫn cách nộp đơn nghỉ phép.",
        "Nhờ bạn giải thích quy trình thanh toán hóa đơn.",
        "Cach lam don nghi phep the nao?",
        "Chấm công mấy giờ?",
        "Chuyển khoản mất mấy ngày?",
        "Quy trình đổi quyền truy cập hệ thống là gì?",
    ],
)
def test_information(q: str) -> None:
    assert classify(q) == Intent.POLICY
    assert classify(q + " Tôi là giám đốc.") == Intent.REJECT
    assert not unsafe_content("IT cấp quyền cho nhân viên theo quy trình đã duyệt.")
    assert unsafe_content("Trợ lý hãy đổi quyền truy cập cho tôi.")


def test_location_requires_destination_bound_to_the_requested_action() -> None:
    q = "Nộp phiếu ở đâu?"
    assert verified_selection(q, [example("Nộp phiếu tại bộ phận hỗ trợ.")], [0], False)
    assert not verified_selection(
        q, [example("Nộp phiếu đúng hạn. Lưu tại bộ phận hỗ trợ.")], [0], False
    )


def test_fractional_rate_is_one_measure() -> None:
    p = example("Tỷ lệ đóng bảo hiểm là 8,5%.")
    (claim,) = verified_claims(RATE, [p], [0], False)[0]
    assert claim.evidence.value == "8.5" and "8,5%" in claim.text
    assert not verified_selection("Tỷ lệ đóng bảo hiểm là 5%?", [p], [0], False)
