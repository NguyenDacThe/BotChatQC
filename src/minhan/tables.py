"""Exact lookups for fully aligned grade-band tables."""

import re
from dataclasses import dataclass

from minhan.intent import folded
from minhan.kb import clean, plain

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
        q = question.upper()
        return (
            re.findall(r"\b[A-Z]\d+\b", q) in [[g] for g in self.members]
            and re.findall(r"\bVÙNG ([A-Z])\b", q) == [self.zone]
            and re.findall(r"\b(?:NGÀY|ĐÊM)\b", q) == [self.period.upper()]
            and bool(re.search(r"\b" + re.escape(self.item.upper()) + r"\b", q))
        )

    def single_lookup(self, question: str) -> bool:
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
            r"\b(?:theo|phiên|bản|cũ|hiện hành|của|quy chế|quy định|chính sách|công tác phí|công tác|trần|mức|định mức|tối đa|mỗi|đêm|ngày|cho|là|bao nhiêu|bảng|ở|cấp bậc|cấp|vnd|người)\b",
            " ",
            q,
        )
        return not q.strip(" ,?.") and not (
            "cũ" in question.casefold() and "hiện hành" in question.casefold()
        )

    def render(self) -> str:
        return f"{self.item} vùng {self.zone} mỗi {self.period} ({self.band}): {self.amount} {self.unit}."


TOTAL = re.compile(
    r"(?:tính )?tổng (?:trần )?lưu trú (?:một|1) đêm và (?:phụ cấp )?ăn (?:một|1) ngày "
    r"cho ([a-z]\d+) (?:ở )?vùng ([a-z])(?: là bao nhiêu)?[?.]?",
    re.I,
)


def render_total(cells: tuple[Rate, ...], grade: str, zone: str) -> tuple[str, str] | None:
    rates = [r for r in cells if grade in r.members and r.zone == zone]
    if len(rates) != 2 or any(r.unit != "VND/người" for r in rates):
        return None
    night, day = sorted(rates, key=lambda r: r.period != "đêm")
    if (
        (night.period, day.period) != ("đêm", "ngày")
        or night.band != day.band
        or night.item.casefold() not in {"lưu trú", "trần lưu trú"}
        or day.item.casefold() not in {"ăn", "phụ cấp ăn"}
    ):
        return None
    amount = sum(int(r.amount.replace(".", "")) for r in rates)
    rendered = f"{amount:,}".replace(",", ".")
    explanation = f"{night.render()} {day.render()} Tổng hai định mức: {night.amount} + {day.amount} = {rendered} VND/người."
    return explanation, night.band


@dataclass(frozen=True)
class Row:
    header: str
    raw: str
    description: str
    rates: tuple[Rate, ...]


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
