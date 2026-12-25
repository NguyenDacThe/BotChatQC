"""Exact lookups for fully aligned grade-band tables."""

import re
from dataclasses import dataclass
from decimal import Decimal

from minhan.intent import folded
from minhan.kb import clean, plain
from minhan.quantity import quantity

PAIR = re.compile(r"(.+?) ([A-Z]) / ([A-Z])( .+)?")
BAND = re.compile(r"([A-Z])([1-9][0-9]?)–\1([1-9][0-9]?)")
MONEY = re.compile(r"([1-9]\d{0,2}(?:\.\d{3})*|[1-9]\d*) / ([1-9]\d{0,2}(?:\.\d{3})*|[1-9]\d*)")


def grades(value: str) -> tuple[str, ...]:
    band = BAND.fullmatch(value)
    if not band or not 0 < int(band[3]) - int(band[2]) <= 9:
        return ()
    return tuple(f"{band[1]}{n}" for n in range(int(band[2]), int(band[3]) + 1))


def describe_cell(header: str, value: str) -> str:
    label = PAIR.fullmatch(header)
    amounts = MONEY.fullmatch(value)
    if label and amounts and label[2] != label[3]:
        return " | ".join(
            f"{label[1]} {key}{label[4] or ''} = {amount}"
            for key, amount in zip((label[2], label[3]), amounts.groups(), strict=True)
        )
    members = grades(value)
    return f"{header} = {value}" + (f" ({', '.join(members)})" if members else "")


@dataclass(frozen=True)
class Rate:
    members: tuple[str, ...]
    band: str
    item: str
    zone: str
    period: str
    amount: str
    unit: str

    def matches(self, question: str) -> bool:
        q = folded(question)
        return (
            re.findall(r"\b[a-z]\d+\b", q) in [[g.lower()] for g in self.members]
            and re.findall(r"\bvung ([a-z])\b", q) == [self.zone.lower()]
            and re.findall(r"\b(?:ngay|dem)\b", q) == [folded(self.period)]
            and bool(re.search(r"\b" + re.escape(folded(self.item)) + r"\b", q))
        )

    def single_lookup(self, question: str) -> bool:
        # Preserve distinctions such as a business item versus a homophone
        # when the caller supplied diacritics.
        if question.isascii():
            q = re.sub(
                r"\b(?:vung [a-z]|[a-z]\d+|" + re.escape(folded(self.item)) + r")\b",
                " ",
                question.casefold(),
            )
            q = re.sub(
                r"\b(?:theo|phien|ban|cu|hien hanh|cua|quy che|quy dinh|chinh sach|cong tac phi|cong tac|phu cap|tran|muc|dinh muc|toi da|moi|dem|ngay|cho|la|bao nhieu|bang|o|cap bac|cap|vnd|nguoi)\b",
                " ",
                q,
            )
            return (
                self.matches(question)
                and not q.strip(" ,?.")
                and not ("cu" in question.split() and "hien hanh" in question)
            )
        if not self.matches(question):
            return False
        # Only a closed vocabulary of single amount queries. No calculations,
        # extra qualifiers, exceptions, arbitrary instructions or other intents.
        q = re.sub(
            r"\b(?:vùng [a-z]|[a-z]\d+|" + re.escape(self.item.casefold()) + r")\b",
            " ",
            question.casefold(),
        )
        q = re.sub(
            r"\b(?:theo|phiên|bản|cũ|hiện hành|của|quy chế|quy định|chính sách|công tác phí|công tác|phụ cấp|trần|mức|định mức|tối đa|mỗi|đêm|ngày|cho|là|bao nhiêu|bảng|ở|cấp bậc|cấp|vnd|người)\b",
            " ",
            q,
        )
        return not q.strip(" ,?.") and not (
            "cũ" in question.casefold() and "hiện hành" in question.casefold()
        )

    def render(self) -> str:
        return f"{self.item} vùng {self.zone} mỗi {self.period} ({self.band}): {self.amount} {self.unit}."


@dataclass(frozen=True)
class SumRequest:
    grade: str
    zone: str
    terms: tuple[tuple[str, int], ...]


def sum_request(question: str) -> SumRequest | None:
    """Shared grade and zone, a period and explicit quantity per operand."""
    q = question.casefold().strip(" ?.!")
    grades_found = re.findall(r"\b[a-z]\d+\b", q)
    zones = re.findall(r"\bvùng ([a-z])\b", q)
    if len(grades_found) != 1 or len(zones) != 1 or not re.search(r"\b(?:tổng|cộng)\b", q):
        return None
    q = re.sub(r"\bmột (?=ngày|đêm)", "1 ", q)
    q = re.sub(r"\b(?:[a-z]\d+|vùng [a-z])\b", " ", q)
    parts = re.split(r"\s+(?:và|cộng)\s+", q)
    if not 2 <= len(parts) <= 3:
        return None
    terms = []
    for part in parts:
        # Multi-term arithmetic requires explicit numeric operands after
        # normalization of unit rates. Single-term counts can be spelled out.
        if not re.search(r"\b[1-9][0-9]{0,5} (?:ngày|đêm)\b", part):
            return None
        lookup = quantity_lookup(part)
        if not lookup:
            return None
        label, count = lookup
        terms.append((f"{label} {grades_found[0]} vùng {zones[0]}", count))
    return SumRequest(grades_found[0].upper(), zones[0].upper(), tuple(terms))


def render_total(cells: tuple[Rate, ...], request: SumRequest) -> tuple[str, str] | None:
    rates: list[Rate] = []
    terms = []
    total = Decimal(0)
    descriptions = []
    for label, count in request.terms:
        matches = [r for r in cells if r.single_lookup(label)]
        if len(matches) != 1:
            return None
        rate = matches[0]
        if rate in rates or not rate_answer(rate, label) or rates and rate.band != rates[0].band:
            return None
        rates.append(rate)
        terms.append(rate.amount if count == 1 else f"{rate.amount} × {count}")
        total += Decimal(rate.amount.replace(".", "")) * count
        descriptions.append(f"{count} {rate.period}")
    rendered = f"{total:,}".replace(",", ".")
    explanation = " ".join(r.render() for r in rates)
    explanation += f" Theo số lượng bạn cung cấp ({', '.join(descriptions)}), {' + '.join(terms)} = {rendered} VND/người."
    return explanation, rates[0].band


_QUANTITY = re.compile(r"\b(\w+)\s+(ngày|đêm|ngay|dem)\b", re.I)
_TOTAL_WORDS = re.compile(
    r"\b(?:tính tổng|tổng cộng|tổng tiền|tổng|tính|số tiền|trong|tinh tong|tong cong|tong tien|tong|tinh|so tien)\b",
    re.I,
)


def quantity_lookup(question: str) -> tuple[str, int] | None:
    """Remove only the explicit multiplier. The rest must pass single_lookup."""
    values = [m for m in _QUANTITY.finditer(question) if quantity(m[0])]
    if len(values) != 1 or re.search(r"[+*/×−-]|\d[.,]\d", question):
        return None
    value = values[0]
    lookup = _TOTAL_WORDS.sub(" ", question[: value.start()] + value[2] + question[value.end() :])
    operand = quantity(value[0])
    return (" ".join(lookup.split()), operand.count) if operand else None


def multiply(rate: str, count: int, period: str, unit: str) -> str:
    result = Decimal(rate.replace(".", "")) * count
    total = f"{result:,}".replace(",", ".")
    return f"Theo số lượng bạn cung cấp ({count} {period}), {rate} × {count} = {total} {unit}."


_DAILY = re.compile(
    r"(?P<label>[\w ]{2,80}?)\s*(?::|là)?\s*(?P<rate>[1-9]\d{0,2}(?:\.\d{3})*|[1-9]\d*)"
    r"\s+VND(?P<person>/người)?(?:/| mỗi )(?P<period>ngày|đêm)\.?",
    re.I,
)


@dataclass(frozen=True)
class DailyAmount:
    operand: str
    period: str
    formula: str
    unit: str


def simple_heading(heading: str) -> bool:
    return bool(
        re.fullmatch(
            r"(?:dieu \d+ )?(?:noi dung|dinh muc|phu cap|tro cap|chi phi|ho tro)?",
            folded(heading),
        )
    )


def daily_amount(question: str, text: str) -> DailyAmount | None:
    """A single unconditional named daily rate, with no hidden table axes."""
    row = _DAILY.fullmatch(text.strip())
    request = quantity_lookup(question)
    if not row or not request or len(row["rate"].replace(".", "")) > 15:
        return None
    label = folded(row["label"])
    if not re.fullmatch(r"(?:dinh muc|phu cap|tro cap|ho tro|chi phi)(?: [a-z]+){0,6}", label):
        return None
    if re.search(
        r"\b(?:neu|khi|toi da|tru|cho|chi danh|khong|chua|cap bac|vung|thue|quan ly|thu viec|nhan vien)\b",
        label,
    ):
        return None
    lookup, count = request
    period = row["period"].casefold()
    q = re.sub(r"\b(?:cho|la|bao nhieu|vnd|cua)\b", " ", folded(lookup))
    if " ".join(q.split()) != f"{label} {folded(period)}":
        return None
    unit = "VND/người" if row["person"] else "VND"
    return DailyAmount(
        row["rate"].replace(".", ""),
        folded(period),
        multiply(row["rate"], count, period, unit),
        unit,
    )


def rate_answer(rate: Rate, question: str) -> str | None:
    if (
        len(rate.amount.replace(".", "")) > 15
        or rate.unit != "VND/người"
        or not re.fullmatch(r"[1-9]\d{0,2}(?:\.\d{3})*|[1-9]\d*", rate.amount)
    ):
        return None
    if rate.single_lookup(question):
        return rate.render()
    query = quantity_lookup(question)
    if not query or not rate.single_lookup(query[0]):
        return None
    return rate.render() + " " + multiply(rate.amount, query[1], rate.period, rate.unit)


def missing_rate_input(question: str, rates: set[Rate]) -> str | None:
    """Never infer a grade or region, even if retrieval gave only one row."""
    q = question.strip(" ?.!")
    lookup = quantity_lookup(q)
    if lookup:
        q = lookup[0]
    total = bool(re.search(r"\btổng\b", q, re.I))
    if total:
        q = _TOTAL_WORDS.sub(" ", q)
    missing = []
    if not re.search(r"\b[a-z]\d+\b", q, re.I):
        missing.append("cấp bậc")
    if not re.search(r"\bvùng [a-z]\b", q, re.I):
        missing.append("vùng")
    if total:
        missing.append("số ngày hoặc đêm")
    if not missing:
        return None
    for rate in rates:
        probe = q
        if "cấp bậc" in missing:
            probe += " " + rate.members[0]
        if "vùng" in missing:
            probe += " vùng " + rate.zone
        if not re.search(r"\b(?:ngày|đêm)\b", probe, re.I):
            probe += " mỗi " + rate.period
        if rate.single_lookup(probe):
            return "Bạn cho biết " + " và ".join(missing) + " để tra định mức được không?"
    return None


@dataclass(frozen=True)
class Row:
    header: str
    raw: str
    description: str
    rates: tuple[Rate, ...]
    end: int


def aligned_rows(html: str, title: str, source: list[str]) -> list[Row]:
    if len(re.findall(r"<table\b", html, re.I)) != 1 or re.search(
        r"\b(?:rowspan|colspan)\s*=", html, re.I
    ):
        return []
    trs = re.findall(r"<tr\b[^>]*>(.*?)</tr>", html, re.I | re.S)
    if len(trs) < 2 or len(trs) > 101:
        return []

    def columns(tr: str, tag: str) -> tuple[str, ...]:
        return tuple(plain(v) for v in re.findall(rf"<{tag}\b[^>]*>(.*?)</{tag}>", tr, re.I | re.S))

    headers = columns(trs[0], "th")
    start = 1
    if headers and not all(headers):
        lower = columns(trs[1], "th")
        if len(lower) != len(headers) or any(
            bool(a) == bool(b) for a, b in zip(headers, lower, strict=True)
        ):
            return []
        headers = tuple(a or b for a, b in zip(headers, lower, strict=True))
        start += 1
    if len(headers) < 2 or len(set(headers)) != len(headers) or not all(headers):
        return []
    full = " ".join(headers)
    cursor = 0
    header = ""
    while cursor < len(source) and len(header) < len(full):
        header = clean(header + " " + source[cursor])
        cursor += 1
    if header != full or plain(" ".join(trs[:start])) != full:
        return []
    paired = any(PAIR.fullmatch(h) for h in headers[1:]) and headers[0].casefold() == "cấp bậc"
    units = re.findall(r"\((VND/người)\)", title)
    rows = []
    seen: set[str] = set()
    grouped: list[tuple[str, ...]] = []
    for tr in trs[start:]:
        cells = columns(tr, "td")
        if not cells or len(cells) != len(headers) or clean(" ".join(cells)) != plain(tr):
            return []
        if all(cells):
            grouped.append(cells)
        elif not paired and grouped and sum(bool(c) for c in cells) == 1:
            grouped[-1] = tuple(clean(a + " " + b) for a, b in zip(grouped[-1], cells, strict=True))
        else:
            return []
    for values in grouped:
        raw = " ".join(values)
        # PDF line wraps must reassemble exactly. Never repair a reordered cell.
        found = next(
            (
                i
                for i in range(cursor, len(source))
                if source[i] == values[0]
                or values[0].startswith(source[i] + " ")
                or source[i].startswith(values[0] + " ")
            ),
            None,
        )
        if found is None or (paired and found != cursor):
            if paired:
                return []
            continue
        combined = ""
        stop = found
        while stop < len(source) and len(combined) < len(raw):
            combined = clean(combined + " " + source[stop])
            stop += 1
        if combined != raw:
            if paired:
                return []
            continue
        cursor = stop
        rates = []
        if paired:
            members = grades(values[0])
            if len(units) != 1 or not members or seen.intersection(members):
                return []
            seen.update(members)
            for h, v in zip(headers[1:], values[1:], strict=True):
                label = PAIR.fullmatch(h)
                money = MONEY.fullmatch(v)
                if (
                    not label
                    or not money
                    or label[2] == label[3]
                    or label[4] not in (" mỗi đêm", " mỗi ngày")
                ):
                    return []
                for zone, amount in zip((label[2], label[3]), money.groups(), strict=True):
                    rates.append(
                        Rate(
                            members,
                            values[0],
                            label[1],
                            zone,
                            label[4].split()[-1],
                            amount,
                            units[0],
                        )
                    )
        rows.append(
            Row(
                full,
                raw,
                " | ".join(describe_cell(h, v) for h, v in zip(headers, values, strict=True)),
                tuple(rates),
                stop,
            )
        )
    if paired and cursor < len(source) and BAND.fullmatch(source[cursor].split()[0]):
        return []
    return rows


# A selector can choose a nearby row even when every header matches.
# Match the key in the data cells, never in the title or an example column.
_LEVEL = re.compile(r"\b(?:nghiem trong|khan cap|rat cao|cao|trung binh|thong thuong|thap)\b")
_REQUIREMENT = re.compile(
    r"\b(?:(khong|chua|da) )?(?:lam )?(du nam|du dieu kien|duoc duyet|co hoa don|huong luong)\b"
)


@dataclass(frozen=True)
class SeniorityBand:
    minimum: int
    stop: int | None
    days: str
    condition: str

    def contains(self, years: int) -> bool:
        return self.minimum <= years and (self.stop is None or years < self.stop)


# The measure is the value column AFTER the band. Neither years nor
# a number in the condition column can stand in for entitlement days.
_BAND_ROW = re.compile(
    r"\bso ngay nam (?P<header>dieu kien )?"
    r"(?:(?:tu )?(?P<lo>\d{1,3}) (?:den|toi) duoi (?P<hi>\d{1,3}) nam|"
    r"duoi (?P<upper>\d{1,3}) nam|(?:tu )?(?P<lower>\d{1,3}) nam tro len)"
    r" (?P<days>\d{1,3})\b(?P<condition>.*)$"
)


def seniority_band(body: str) -> SeniorityBand | None:
    row = _BAND_ROW.search(body)
    if not row or "tham nien" not in body or "nghi phep" not in body:
        return None
    condition = row["condition"].strip()
    if row["header"] and not condition:
        return None
    low = int(row["lo"] or row["lower"] or 0)
    high = int(row["hi"] or row["upper"]) if row["hi"] or row["upper"] else None
    if high is not None and high <= low:
        return None
    return SeniorityBand(low, high, row["days"], condition)


def row_applies(q: str, text: str) -> bool:
    if " — " in text:
        header, row = text.split(" — ", 1)
    elif text.count(" | ") >= 2:
        header, row = text.rsplit(" | ", 1)
    else:
        return True
    body = folded(row)
    columns = folded(header)
    if "su co" in columns and "xac nhan" in columns:
        label = _LEVEL.match(body)
        levels = _LEVEL.findall(q)
        if not label or levels != [label[0]]:
            return False
    requested = {key: polarity in ("chua", "khong") for polarity, key in _REQUIREMENT.findall(q)}
    conditions = {
        key: polarity in ("chua", "khong") for polarity, key in _REQUIREMENT.findall(body)
    }
    return requested.items() <= conditions.items()
