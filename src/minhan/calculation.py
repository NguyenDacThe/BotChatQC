"""Closed, extractive joins for POL-04. No executable expression language."""

import re
from dataclasses import dataclass
from decimal import Decimal
from typing import TYPE_CHECKING

from minhan.quantity import Operation, quantity
from minhan.tables import Rate, daily_amount, rate_answer, simple_heading, sum_request

if TYPE_CHECKING:
    from minhan.live import Passage


@dataclass(frozen=True)
class Calculation:
    operation: Operation
    # One witness per input. Never attach one source's conditions to another.
    inputs: tuple[tuple[int, str], ...]
    formula: str


def _money(value: Decimal) -> str:
    return f"{value:,}".replace(",", ".")


def _rate(candidates: list["Passage"], lookup: str) -> list[tuple[int, Rate]]:
    return [
        (i, rate)
        for i, p in enumerate(candidates)
        for rate in p.rates
        if rate.single_lookup(lookup) and rate_answer(rate, lookup)
    ]


# Only an identified, approved activity supplies a document quantity.
# A filing deadline, an example, or the duration of a different activity cannot.
_ACTIVITY = r"(?:chuyến công tác|khóa đào tạo|đợt kiểm thử) [\w ]{1,44}?"
_DURATION = re.compile(
    rf"(?P<name>{_ACTIVITY}) đã được (?:phê )?duyệt (?:kéo dài|trong) (?P<count>\w+ (?P<unit>ngày|đêm))\.?",
    re.I,
)


def _document_count(question: str, choices: list["Passage"]) -> Calculation | None:
    request = re.fullmatch(
        rf"(?:tính )?tổng (?P<rate>.+?) cho (?P<name>{_ACTIVITY})", question.strip(" ?."), re.I
    )
    if not request or re.search(r"\b(?:không|chưa|trừ|hoặc|nếu|và)\b", request["name"], re.I):
        return None
    matches = [
        (i, m)
        for i, p in enumerate(choices)
        if not p.rates
        and (m := _DURATION.fullmatch(p.text.strip()))
        and m["name"].casefold() == request["name"].casefold()
    ]
    if len(matches) != 1:
        return None
    i, source = matches[0]
    if not simple_heading(choices[i].heading):
        return None
    amount = quantity(source["count"])
    if not amount:
        return None
    lookup = request["rate"] + " mỗi " + source["unit"]
    rates = _rate(choices, lookup)
    if len(rates) != 1:
        return None
    j, r = rates[0]
    total = Decimal(r.amount.replace(".", "")) * amount.count
    formula = f"Theo số lượng trong tài liệu ({source['count']}), {r.amount} × {amount.count} = {_money(total)} {r.unit}."
    return Calculation(Operation.MULTIPLY, ((j, r.render()), (i, choices[i].text)), formula)


def compose(question: str, choices: list["Passage"]) -> Calculation | None:
    """Join a row with a documented duration or a second unconditional daily rate."""
    if not any(p.rates for p in choices) or not any(not p.rates for p in choices):
        return None
    if re.search(r"[+*/×−-]|\d[.,]\d", question):
        return None
    request = sum_request(question)
    if not request:
        return _document_count(question, choices)
    sources: list[tuple[int, str]] = []
    terms = []
    total = Decimal(0)
    seen = set()
    for lookup, count in request.terms:
        # A prose term has no grade/region axes. Both monetary dimensions
        # must still agree (VND/person, corresponding day/night count).
        label = lookup.removesuffix(f" {request.grade.lower()} vùng {request.zone.lower()}")
        probe = re.sub(r"\b(ngày|đêm)\b", rf"{count} \1", label)
        rows = _rate(choices, lookup)
        prose = [
            (i, a)
            for i, p in enumerate(choices)
            if not p.rates and simple_heading(p.heading) and (a := daily_amount(probe, p.text))
        ]
        if len(rows) + len(prose) != 1:
            return None
        if rows:
            i, r = rows[0]
            display = r.render()
            unit = r.unit
            value = Decimal(r.amount.replace(".", ""))
        else:
            i, a = prose[0]
            display = choices[i].text
            unit = a.unit
            value = Decimal(a.operand)
        if unit != "VND/người" or (i, display) in seen or len(str(value)) > 15:
            return None
        seen.add((i, display))
        sources.append((i, display))
        terms.append(f"{_money(value)} × {count}")
        total += value * count
    if not {bool(choices[i].rates) for i, _ in sources} == {True, False}:
        return None
    return Calculation(
        Operation.SUM,
        tuple(sources),
        f"Theo số lượng bạn cung cấp, {' + '.join(terms)} = {_money(total)} VND/người.",
    )
