"""Bind business activities to local time expressions before token folding loses punctuation."""

import re
from dataclasses import dataclass, replace

from minhan.facts import Fact, Kind, fact
from minhan.intent import folded
from minhan.quantity import CARDINAL, Operation, Quantity, quantity

# The clock grammar deliberately excludes cross-midnight arithmetic.
_CLOCK = r"(?<!\d)([01]?\d|2[0-3])[:h]([0-5]\d)(?!\d)"
_INTERVAL = re.compile(_CLOCK + r"\s*(?:đến|den|tới|toi|[-–—])\s*" + _CLOCK, re.I)
_COUNTED = re.compile(rf"\b({CARDINAL}) (ngay|tuan|thang)\b")
_PERIOD = re.compile(r"\b(?:moi|hang|tren|theo|tung|trong) (ngay|tuan|thang)\b")
_DURATION = re.compile(
    r"\b(\d+) (gio|tieng|phut|lan)(?: (?:moi|hang|mot|tren|tung) (ngay|tuan|thang))?\b"
)
_DAY = r"(?:thu (?:hai|ba|tu|nam|sau|bay)|chu nhat)"
_DAYS = re.compile(rf"\b({_DAY})(?: (den|toi) ({_DAY})|((?: (?:va )?{_DAY})+))\b")
_CALENDAR = re.compile(r"\b(?:thu (?:may|nao)|ngay nao|cac thu|nhung thu)\b")
_ACTIVITY = re.compile(
    r"\b(?:nghi trua|nghi giua ngay|nghi giua ca|lam viec|gio lam(?! viec)|gio hanh chinh|lich tieu chuan|ca lam|truc|bao tri|tiep nhan|mo cua)\b"
)
_ROLE = re.compile(
    r"\b(?:nhan vien|quan ly|thuc tap sinh|thu viec|cong tac vien|giam doc|hr|it|finance|truong phong|ca dem|ca sang|ca chieu|ban thoi gian|toan thoi gian|tu xa|van phong)\b"
)
_TIME_QUESTION = re.compile(
    r"\b(?:may gio|gio nao|bao nhieu (?:gio|phut)|may phut|bao lau|khung gio|tu may|lich|gio (?:lam|nghi|mo cua|truc)|thoi gian)\b"
)
_OTHER = re.compile(
    r"\b(?:nop|gui|bao truoc|luu ho so|xu ly|phan hoi|xac nhan|bao cao|nghi phep|nghi om|cong tac|cham cong|lam them|tang ca|thoi han)\b"
)
_LINK = re.compile(
    r"^(?:(?:tieu chuan|hang ngay|binh thuong|theo quy dinh|bat dau|keo dai|la|tu|trong|moi ngay|toi da|toi thieu|it nhat|khong qua|tu thu \w+ den thu \w+|cua cong ty|chinh thuc) )*$"
)


def activity(label: str) -> str:
    if label in ("nghi giua ngay", "nghi trua"):
        return "nghi trua"
    if label in ("gio lam", "gio hanh chinh", "ca lam", "lich tieu chuan"):
        return "lam viec"
    return label


@dataclass(frozen=True)
class Schedule:
    action: str
    kind: Kind
    unit: str
    period: str
    operand: Quantity | None = None

    @property
    def operation(self) -> Operation:
        return self.operand.operation if self.operand else Operation.LOOKUP


def _axis(q: str) -> tuple[str, Quantity | None]:
    """Consume exactly one calendar quantity, retaining any unexplained numbers."""
    counts = list(_COUNTED.finditer(q))
    if len(counts) != 1:
        return q, None
    hit = counts[0]
    # Never consume a suffix of a compound cardinal, e.g. "thirty one".
    if re.search(rf"\b(?:{CARDINAL}|tram|nghin|ngan|le|linh|muoi) $", q[: hit.start()]):
        return q, None
    operand = quantity(hit[0])
    prefix = re.sub(r"\b(?:trong|cho) $", "", q[: hit.start()])
    return prefix + "moi " + hit[2] + q[hit.end() :], operand


def period_modifier(q: str) -> bool:
    return _PERIOD.fullmatch(_axis(q)[0].strip()) is not None


def schedule(q: str, hint: Schedule | None = None) -> Schedule | None:
    q, operand = _axis(q)
    match = _ACTIVITY.search(q)
    calendar = _CALENDAR.search(q)
    frequency = re.search(r"\b(?:may|bao nhieu|so) lan\b", q)
    # Duration nouns carry a dimension even without an explicit unit.
    # A selector can resolve an indirect request only with independent
    # evidence of the activity, a quantity question and a calendar anchor.
    amount = re.search(r"\b(?:thoi luong|so gio|so phut|tong gio|tong so tieng)\b", q)
    period = _PERIOD.search(q)
    indirect = False
    if hint and hint.kind == Kind.DURATION and period and match:
        # A missing unit is tolerable. An unbound object (people, wages,
        # overtime, etc.) is not. Do not let a matching calendar word
        # turn another quantity into hours.
        rest = _PERIOD.sub(" ", _ACTIVITY.sub(" ", q))
        rest = re.sub(r"\b(?:nhan vien|cong ty|theo quy dinh|tieu chuan|la|thi|trong)\b", " ", rest)
        indirect = " ".join(rest.split()) == "bao nhieu"
    if (
        not match
        or not (calendar or frequency or amount or indirect or _TIME_QUESTION.search(q))
        or _OTHER.search(q)
        or re.search(r"\b(?:may|nhieu|so) ngay lam viec\b", q)
    ):
        return None
    duration = re.search(r"\b(?:bao nhieu (gio|phut)|may (phut)|bao lau)\b", q)
    if calendar:
        return Schedule(activity(match[0]), Kind.WEEKDAY, "weekday", "")
    if frequency:
        return Schedule(
            activity(match[0]), Kind.FREQUENCY, "lan", period[1] if period else "", operand
        )
    clock = re.search(r"\b(?:khung gio|tu may|bat dau|ket thuc|gio nao)\b", q)
    if clock and (duration or amount or period):
        return None
    unit = next((v for v in duration.groups() if v), "") if duration else ""
    if amount and not unit:
        unit = "phut" if "phut" in amount[0] else "gio" if "gio" in amount[0] else ""
    return Schedule(
        activity(match[0]),
        Kind.DURATION if duration or amount or period else Kind.CLOCK,
        unit or ("gio" if period and not amount and not indirect else ""),
        period[1] if period else "",
        operand,
    )


def _measures(text: str, target: str) -> list[Fact]:
    # Interval placeholders are lexical tokens, never decimal numbers.
    intervals = list(_INTERVAL.finditer(text))
    tokens = folded(_INTERVAL.sub(" clockrange ", text.replace("/", " moi ")))
    if tokens.split().count("clockrange") != len(intervals):
        return []
    matches = list(_ACTIVITY.finditer(tokens))
    result = []
    for i, match in enumerate(matches):
        if activity(match[0]) != target:
            continue
        tail = tokens[
            match.end() : matches[i + 1].start() if i + 1 < len(matches) else len(tokens)
        ].strip()
        days = _DAYS.search(tail)
        if days and _LINK.fullmatch(tail[: days.start()]):
            weekdays = f"{days[1]}–{days[3]}" if days[2] else days[0]
            result.append(
                replace(
                    fact(tokens, Kind.WEEKDAY, weekdays, "weekday"),
                    action=target,
                    comparator="range" if days[2] else "set",
                )
            )
        prefix, marker, _ = tail.partition("clockrange")
        if marker and _LINK.fullmatch(prefix):
            clock = intervals[tokens[: match.end()].split().count("clockrange")]
            h, m, h2, m2 = map(int, clock.groups())
            if (h, m) >= (h2, m2):
                continue
            times = (f"{h:02}:{m:02}", f"{h2:02}:{m2:02}")
            result.append(
                replace(
                    fact(tokens, Kind.CLOCK, "–".join(times), "clock"),
                    action=target,
                    interval=times,
                    comparator="range",
                )
            )
        end = 0
        for value in _DURATION.finditer(tail):
            between = tail[end : value.start()]
            if not _LINK.fullmatch(between):
                break
            # A slash always binds a denominator. Do not drop an unknown one.
            if not value[3] and tail[value.end() :].startswith(" moi "):
                break
            result.append(
                replace(
                    fact(
                        tokens,
                        Kind.FREQUENCY if value[2] == "lan" else Kind.DURATION,
                        value[1],
                        "gio" if value[2] == "tieng" else value[2],
                    ),
                    action=target,
                    period=value[3] or "",
                    comparator=comparator(between),
                )
            )
            end = value.end() + 1
    return result


def contains_measure(quote: str, proof: Fact) -> bool:
    """The quote must witness the same measure, not another one in the rule."""
    if not proof.unit:
        return bool(folded(quote))
    if proof.interval:
        for interval in _INTERVAL.finditer(quote):
            h, m, h2, m2 = map(int, interval.groups())
            if (f"{h:02}:{m:02}", f"{h2:02}:{m2:02}") == proof.interval:
                return True
        return False
    if proof.kind == Kind.WEEKDAY:
        return any(
            (f"{d[1]}–{d[3]}" if d[2] else d[0]) == proof.value
            for d in _DAYS.finditer(folded(quote))
        )
    if proof.period and proof.unit == "vnd":
        normalized = folded(quote.replace(".", "").replace("/", " "))
        return bool(
            re.search(
                rf"\b{re.escape(proof.value)} vnd (?:nguoi )?(?:moi )?{re.escape(proof.period)}\b",
                normalized,
            )
        )
    if proof.period:
        return any(
            (m[1], "gio" if m[2] == "tieng" else m[2], m[3])
            == (proof.value, proof.unit, proof.period)
            for m in _DURATION.finditer(folded(quote.replace("/", " moi ")))
        )
    # An aligned table can supply the unit via a separate column header.
    number = re.sub(r"(?<=\d)\.(?=\d{3}\b)", "", quote)
    number = re.sub(r"(?<=\d),(?=\d)", ".", number)
    return bool(re.search(rf"(?<![\d.]){re.escape(proof.value)}(?!\d|\.\d)", number))


def comparator(text: str) -> str:
    if re.search(r"\b(?:toi da|khong qua|khong vuot qua)\b", text):
        return "maximum"
    if re.search(r"\b(?:toi thieu|it nhat)\b", text):
        return "minimum"
    return "exact"


def prove_schedule(req: Schedule, q: str, text: str, heading: str = "") -> Fact | None:
    q, operand = _axis(q)
    # The lookup witness proves one period. Never return it as a derived
    # total for an unresolved or fractional span.
    if _COUNTED.search(q):
        return None
    if req.operation == Operation.MULTIPLY:
        if (
            req.kind not in (Kind.DURATION, Kind.FREQUENCY)
            or not req.period
            or not re.search(r"\btinh tong\b", q)
        ):
            return None
        q = q.replace("tinh tong", "tong")
    if operand != req.operand or re.search(
        r"\b(?:ruoi|nua|le|khoang|hon|gan|den|toi) moi (?:ngay|tuan|thang)\b|\b(?:ruoi|nua)\b",
        q,
    ):
        return None
    body = folded(heading + " " + text)
    if re.search(r"\b(?:bao nhieu|may|so) (?:ngay|tuan|thang|nam|giay|tien|vnd)\b", q):
        return None
    if req.kind == Kind.WEEKDAY and re.search(r"\b(?:gio|phut|lan|thang|nam|bao lau)\b", q):
        return None
    if req.kind == Kind.FREQUENCY and (not req.period or re.search(r"\b(?:gio|phut)\b", q)):
        return None
    restrictions = r"\b(?:ngoai gio|ca toi|ca dem|thu viec|lam them|tang ca|ngay le|cuoi tuan)\b"
    if set(re.findall(restrictions, body)) != set(re.findall(restrictions, q)):
        return None
    if re.search(r"\b(?:gio|phut) moi\b", q) and not req.period:
        return None
    if (
        len(set(_PERIOD.findall(q))) > 1
        or re.search(r"\b(?:tong cong|tong so)\b", q)
        and (not req.period or req.kind not in (Kind.DURATION, Kind.FREQUENCY))
    ):
        return None
    if re.search(
        r"\b(?:tien|chi phi|thu nhap|luong theo|tinh tong|cong lai|nhan voi|binh quan|trung binh|chenh lech|quy doi|chia cho)\b",
        q,
    ):
        return None
    roles = set(_ROLE.findall(q))
    context = set(_ROLE.findall(body))
    # HR may be mentioned solely as the calendar publisher.
    if (
        "hr" in context
        and "hr" not in roles
        and not re.search(r"\bdo hr (?:thong bao|cong bo)\b", body)
    ):
        return None
    if roles - context - {"nhan vien"} or context - roles - {
        "nhan vien",
        "van phong",
        "tu xa",
        "hr",
    }:
        return None
    if re.search(r"\b(?:khong|chua) (?:lam viec|nghi|ap dung|duoc|truc|co lich)\b", body):
        return None
    if re.search(
        rf"\b(?:khong|chua|neu|tru khi|{_DAY}|ngay le|ngay nghi|ngoai le|cuoi tuan|\d+)\b",
        q,
    ):
        return None
    if len({activity(m) for m in _ACTIVITY.findall(q)}) != 1:
        return None
    # Polarity belongs to the statement supplying the measure. A separate
    # exclusion (e.g. a non-working day) still qualifies the rendered rule.
    measures = [
        measure
        for statement in re.split(r"(?<=[.!?])\s+", text)
        for measure in _measures(statement, req.action)
    ]
    matched = [
        v for v in measures if v.kind == req.kind and (not req.period or v.period == req.period)
    ]
    if (
        not matched
        and req.kind == Kind.DURATION
        and not req.period
        and req.action.startswith("nghi ")
    ):
        # Report the documented endpoints only. No subtraction of an
        # unverified break from gross working time.
        matched = [v for v in measures if v.kind == Kind.CLOCK]
    if len(matched) != 1:
        return None
    proof = matched[0]
    if req.operation == Operation.MULTIPLY and (
        not proof.value.isdecimal()
        or len(proof.value) > 9
        or proof.comparator != "exact"
        or proof.period != req.period
        or proof.unit not in ("gio", "phut", "lan")
    ):
        return None
    if proof.negative:
        return None
    if proof.kind != Kind.CLOCK and req.unit and proof.unit != req.unit:
        return None
    if comparator(q) != "exact" and comparator(q) != proof.comparator:
        return None
    return proof


# Closed grammar for an activity and its deadline. A time in the
# antecedent ("HR ... trước 3 ngày") cannot supply the action's deadline.
_DEADLINE = re.compile(
    r"(?:(?P<actor>hr|it|finance|don vi chu tri|nhan su|nhan vien) )?"
    r"(?P<action>to chuc|chuan bi|thuc hien|danh gia|bao cao|kiem tra|doi chieu|kiem ke|ban giao|hoan thanh|cap nhat|phe duyet) "
    r"(?P<object>[a-z]+(?: [a-z]+){0,5}?) (?P<relation>trong|sau|truoc) "
    r"(?:bao nhieu (?P<unit>ngay lam viec|ngay|gio|phut|tuan|thang)|may (?P<short>ngay lam viec|ngay|gio|phut|tuan|thang)|bao lau)"
)
_DEADLINE_VALUE = r"(\d+) (ngay lam viec|ngay|gio|phut|tuan|thang)\b"


def deadline(q: str, text: str) -> Fact | None:
    req = _DEADLINE.fullmatch(q.strip())
    if not req:
        return None
    actor = req["actor"]
    relation = req["relation"]
    action = req["action"] + " " + req["object"]
    if re.search(r"\b(?:khong|chua|hoac|va|neu|tru khi|toi da|toi thieu|it nhat)\b", action):
        return None
    after = re.compile(rf"\b{action} {relation} {_DEADLINE_VALUE}")
    before = re.compile(
        rf"^{relation} {_DEADLINE_VALUE}(?: (?:dau|cuoi) (?:tuan|thang|quy|nam)(?: moi| sau| ke tiep)?)? (?:{actor or ''} )?{action}\b"
    )
    hits = []
    for sentence in re.split(r"[.;!?]\s+", text):
        clause = folded(sentence)
        if re.search(r"\b(?:khong|chua|du kien|tru khi|hoac)\b", clause):
            continue
        match = after.search(clause) or before.search(clause)
        if not match:
            continue
        if match.start() and actor:
            prefix = clause[: match.start()].strip()
            if not re.search(rf"\b{actor}(?: (?:huong den|hoan thanh|phai|can|se))*$", prefix):
                continue
        elif actor and not re.search(rf"\b{actor} {action}\b", clause):
            continue
        unit = req["unit"] or req["short"]
        if unit and unit != match[2] and not (unit == "ngay" and match[2] == "ngay lam viec"):
            continue
        hits.append(
            replace(
                fact(clause, Kind.DURATION, match[1], match[2]),
                action=action,
                comparator={"trong": "maximum", "truoc": "before", "sau": "after"}[relation],
            )
        )
    return hits[0] if len(hits) == 1 else None
