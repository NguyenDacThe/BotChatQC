"""Closed, extractive joins for POL-04. No executable expression language."""

import re
from decimal import Decimal
from typing import TYPE_CHECKING

from minhan.intent import folded
from minhan.quantity import Calculation, Operand, quantity
from minhan.tables import Rate, daily_amount, rate_answer, simple_heading, sum_request

if TYPE_CHECKING:
    from minhan.live import Passage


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
    rf"(?P<name>{_ACTIVITY}) đã được (?:phê )?duyệt (?:kéo dài|trong) (?P<count>[\w ]{{1,32}} (?P<unit>ngày|đêm))\.?",
    re.I,
)


def _document_count(question: str, choices: list["Passage"]) -> Calculation | None:
    request = re.fullmatch(
        rf"(?:tính )?tổng (?P<rate>.+?) cho (?P<name>{_ACTIVITY})", question.strip(" ?."), re.I
    )
    if not request or re.search(r"\b(?:không|chưa|trừ|hoặc|nếu|và)\b", request["name"], re.I):
        return None
    # Approval may be stated on either side of the join. The amount
    # still has to come from a matching, approved activity in the source.
    name = request["name"].casefold()
    for suffix in (" đã được duyệt", " đã được phê duyệt"):
        name = name.removesuffix(suffix)
    matches = [
        (i, m)
        for i, p in enumerate(choices)
        if not p.rates
        and (m := _DURATION.fullmatch(p.text.strip()))
        and m["name"].casefold() == name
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
    prose = [
        (k, a)
        for k, p in enumerate(choices)
        if not p.rates
        and simple_heading(p.heading)
        and (a := daily_amount(request["rate"] + " " + amount.span, p.text))
    ]
    if len(rates) + len(prose) != 1:
        return None
    if rates:
        j, r = rates[0]
        value, unit, display = r.amount.replace(".", ""), r.unit, r.render()
        conditions: tuple[str, ...] = (r.band, r.zone, source["name"])
    else:
        j, a = prose[0]
        if a.period != folded(source["unit"]) or a.unit != "VND/người":
            return None
        value, unit, display = a.operand, a.unit, choices[j].text
        conditions = (source["name"],)
    term = Operand(Decimal(value), amount, unit, display, conditions, j, i)
    return Calculation((term,), ((j, display), (i, choices[i].text)))


def compose(question: str, choices: list["Passage"]) -> Calculation | None:
    """Join a row with a documented duration or a second unconditional daily rate."""
    if not any(not p.rates for p in choices):
        return None
    if re.search(r"[+*/×−-]|\d[.,]\d", question):
        return None
    request = sum_request(question)
    if not request:
        return _document_count(question, choices)
    sources: list[tuple[int, str]] = []
    terms = []
    seen = set()
    for lookup, amount in request.terms:
        # A prose term has no grade/region axes. Both monetary dimensions
        # must still agree (VND/person, corresponding day/night count).
        label = lookup.rsplit(" ", 3)[0]
        probe = re.sub(r"\b(ngày|đêm|ngay|dem)\b", amount.span, label)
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
        conditions = (rows[0][1].band, rows[0][1].zone) if rows else ()
        terms.append(Operand(value, amount, unit, display, conditions, i))
    if not {bool(choices[i].rates) for i, _ in sources} == {True, False}:
        return None
    return Calculation(tuple(terms), tuple(sources))
