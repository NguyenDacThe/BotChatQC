"""Bind an extractive answer to a local predicate and its arguments."""

import re
from dataclasses import dataclass
from enum import StrEnum
from uuid import UUID

from minhan.intent import folded


class Kind(StrEnum):
    CONTENTS = "contents"
    ELIGIBILITY = "eligibility"
    BENEFICIARY = "beneficiary"
    LEAVE = "leave"
    SUBMISSION = "submission"
    NOTICE = "notice"
    RETENTION = "retention"
    BENEFIT = "benefit"
    FEE = "fee"
    LIMIT = "limit"
    PROCEDURE = "procedure"
    EXCEPTION = "exception"
    POLICY = "policy"


_LEAVE = r"nghi (?:om|phep(?: nam)?|le|cuoi|thai san|benh|bu|viec rieng)"
_ROLE = (
    r"nhan vien|can bo|quan ly|truong phong|giam doc|thuc tap sinh|cong tac vien|bo phan \w+|it|hr"
)
_SUBJECT = re.compile(
    rf"\b(?:{_LEAVE}|{_ROLE}|thu viec|chinh thuc|cong tac|truy cap|nghi khong luong|[a-z]\d+)\b"
)
_ATTR = re.compile(
    r"\b(?:tro cap|phu cap|tien thuong|luong|phi xu ly|le phi|han muc|gioi han|chi phi)\b"
)
_DURATION = (
    r"(?P<value>\d+) (?P<unit>ngay(?: lam viec| theo lich| lich)?|gio|phut|tuan|thang|nam)\b"
)
_MONEY = r"(?P<value>\d+(?: trieu| nghin)?) (?P<unit>vnd|usd|dong|phan tram)\b"
_NEGATIVE = re.compile(
    r"\b(?:khong|chua) (?:duoc|huong|gom|can|phai|ap dung|cho phep|co quyen|nghi|cap|tra|la)\b"
)
_QUALIFIERS = re.compile(
    r"\b(?:(?:khong |chua )?(?:co hoa don|du nam|huong luong)|(?:da|chua|khong) duyet|"
    r"(?:duoi|tren|tu|it nhat|toi da|toi thieu|sau|truoc|du) \d+ (?:nam|thang|ngay|gio|trieu|vnd))\b"
)
_EXCEPTION = re.compile(r"\b(?:ngoai tru|tru khi|ngoai le|khong ap dung cho)\b.*")
_ITEM = re.compile(
    r"\b(?:don|giay|phieu|xac nhan|bien ban|bien lai|hoa don|chung tu|ban sao|bao cao|hop dong|to khai|bieu mau|de xuat|bang ke|minh chung|quyet dinh|mau \w+)\b"
)
_TIME = re.compile(
    r"\b(?:thoi han|han (?:gui|nop)|bao lau|bao nhieu ngay|may ngay|so ngay|bao gio)\b"
)
# The value must be a complement of the predicate. Intervening free text
# (e.g. a second payment or a filing obligation) is never a connector.
_LINK = r"(?:(?:la|duoc|toi da|toi thieu|bang|trong|muc|moi nam|den|huong|chi tra|khong qua) )*"


def _kind(q: str) -> Kind:
    if re.search(r"\b(?:ngoai le|ngoai tru|tru khi)\b", q):
        return Kind.EXCEPTION
    if re.search(
        r"\b(?:thanh phan|gom|(?:giay to|chung tu) (?:gi|nao)|ho so (?:can|yeu cau) (?:nhung )?gi)\b",
        q,
    ):
        return Kind.CONTENTS
    if re.search(r"\b(?:ai (?:khong )?(?:duoc|co|la|phai)|doi tuong|ap dung cho ai)\b", q):
        return Kind.BENEFICIARY
    if re.search(r"\b(?:dieu kien|khi nao duoc)\b", q):
        return Kind.ELIGIBILITY
    if (
        _TIME.search(q)
        or re.search(r"\b\d+ ngay\b", q)
        or re.search(r"\b(?:nghi|phep|om|benh) (?:duoc )?(?:may|bao nhieu) (?:tuan|gio|thang)\b", q)
    ):
        if re.search(r"\bluu\b(?! tru (?:vung|moi))", q):
            return Kind.RETENTION
        if re.search(r"\b(?:bao truoc|thong bao)\b", q):
            return Kind.NOTICE
        if re.search(r"\b(?:nop|gui)\b", q):
            return Kind.SUBMISSION
        if re.search(rf"\b{_LEAVE}\b", q):
            return Kind.LEAVE
    if re.search(r"\b(?:thu tuc|cac buoc|trinh tu|cach thuc)\b", q):
        return Kind.PROCEDURE
    if (attr := _ATTR.search(q)) and not re.search(r"\b(?:bao nhieu|may) (?:ngay|thang|gio)\b", q):
        if attr[0] in {"han muc", "gioi han"}:
            return Kind.LIMIT
        if re.search(r"\b(?:muc|bao nhieu|may|vnd|usd|dong|phan tram)\b", q):
            return Kind.FEE if "phi" in attr[0] else Kind.BENEFIT
    return Kind.POLICY


@dataclass(frozen=True)
class Fact:
    kind: Kind
    subjects: frozenset[str]
    value: str
    unit: str
    conditions: frozenset[str]
    exception: str
    negative: bool


def fact(text: str, kind: Kind, value: str, unit: str) -> Fact:
    exception = _EXCEPTION.search(text)
    return Fact(
        kind,
        frozenset(_SUBJECT.findall(text)),
        value,
        unit,
        frozenset(_QUALIFIERS.findall(text)),
        exception[0] if exception else "",
        bool(_NEGATIVE.search(text)),
    )


def requested(q: str) -> Fact:
    unit = re.search(
        r"\b(?:ngay lam viec|ngay theo lich|ngay lich|vnd|usd|phan tram|(?:ngay|gio|thang|nam)(?= (?:phep |nghi )?$))\b",
        q,
    )
    kind = _kind(q)
    if kind in (Kind.LEAVE, Kind.FEE, Kind.LIMIT, Kind.BENEFIT):
        exact = re.search(_DURATION if kind == Kind.LEAVE else _MONEY, q)
        if exact and not re.search(r"\b(?:bao nhieu|may|bao lau|so ngay)\b", q):
            return fact(q, kind, exact["value"], exact["unit"])
    return fact(q, kind, "", unit[0] if unit else "")


@dataclass(frozen=True)
class Claim:
    source_id: str
    version: UUID
    locator: str
    text: str
    evidence: Fact


def clauses(text: str) -> list[str]:
    """Keep lists, dependent clauses and exceptions attached to their rule."""
    if " — " in text or text.count(" | ") >= 2:
        return [text]
    units: list[str] = []
    for sentence in re.split(r"(?<=[.!?;])\s+", text):
        if units and re.match(
            r"(?:tru |ngoai tru |ngoai le |khong ap dung |rieng |tuy nhien |truong hop vuot )",
            folded(sentence),
        ):
            units[-1] += " " + sentence
            continue
        if units and (
            (folded(units[-1]).startswith("ap dung cho ") and re.search(r"\d{1,2}:\d\d", sentence))
            or (folded(units[-1]).endswith("ho so") and folded(sentence).startswith("ho so gom "))
            or (
                units[-1].endswith(";")
                and re.search(r"\d{1,2}:\d\d", units[-1])
                and re.search(r"\d{1,2}:\d\d", sentence)
            )
        ):
            units[-1] += " " + sentence
            continue
        current = ""
        for part in re.split(
            r"(,\s*|\s+(?:và|va|nhưng|nhung|còn|con|trong khi)\s+)", sentence, flags=re.I
        ):
            if not part:
                continue
            if (
                current
                and re.match(
                    rf"(?:(?:muc |chi |so |doi voi )?(?:{_ROLE}|{_LEAVE}|ho so|tro cap|phu cap|phi |le phi|han muc|thoi han|tien thuong|luong|[a-z]\d+)|(?:phai |can )?(?:bao truoc|nop don|nop ho so))\b",
                    folded(part),
                )
                and re.search(
                    r"\b(?:\d+|gom|xac dinh|duoc|khong|luu|huong|nghi|tro cap|ho so|han muc)\b",
                    folded(current),
                )
                and not re.match(
                    r"^(?:neu|khi|trong|it nhat|voi|sau khi|truoc khi|doi voi)\b", folded(current)
                )
            ):
                units.append(
                    re.sub(
                        r"(?:,|\s+(?:và|va|nhưng|nhung|còn|con|trong khi))\s*$",
                        "",
                        current,
                        flags=re.I,
                    )
                )
                current = ""
            current += part
        if current.strip():
            units.append(current.strip())
    return units


def extract(q: str, body: str, table: bool) -> Fact | None:
    """Return a bound fact or abstain. q and body are folded matching copies."""
    req = requested(q)
    kind = req.kind
    clause = re.split(r"\b(?:tru khi|ngoai tru|rieng|tuy nhien)\b", body, maxsplit=1)[0]
    context = fact(clause, kind, "", "")
    if kind != Kind.POLICY:
        if (
            kind == Kind.LEAVE
            and not table
            and re.search(
                r"\b(?:thu viec|cong tac vien|giam doc|truong phong|quan ly|thuc tap sinh)\b",
                clause,
            )
        ):
            if context.subjects - req.subjects - {"nhan vien"}:
                return None
        if len(set(re.findall(rf"\b{_LEAVE}\b", clause))) > 1:
            return None
        if req.negative != context.negative and kind != Kind.EXCEPTION:
            return None
        if not req.subjects <= context.subjects and not table:
            return None
        if not req.conditions <= context.conditions and not table:
            return None
    for marker in ("co hoa don", "du nam", "huong luong", "duyet"):
        if marker in q and {c for c in req.conditions if marker in c} != {
            c for c in context.conditions if marker in c
        }:
            return None
    match = None
    if kind == Kind.LEAVE:
        if table:
            row = re.search(
                r"\bso ngay nam (?:dieu kien )?(?:tu )?\d+ den duoi \d+ nam (\d+)\b", body
            )
            if not row or "tham nien" not in body or "nghi phep" not in body or "nghi om" in q:
                return None
            return fact(body, kind, row[1], "ngay")
        if re.search(
            r"\b(?:nop|gui|bao truoc|thong bao|xac nhan trong|luu|thoi han|truoc \d+)\b", clause
        ):
            return None
        match = re.search(rf"\b{_LEAVE} {_LINK}{_DURATION}", clause) or re.search(
            rf"\b{_DURATION} {_LEAVE}\b", clause
        )
    elif kind in (Kind.RETENTION, Kind.NOTICE, Kind.SUBMISSION):
        if kind == Kind.RETENTION:
            match = re.search(rf"\bluu (?:tru )?{_LINK}{_DURATION}", clause)
        elif kind == Kind.NOTICE:
            match = re.search(rf"\b(?:bao truoc|thong bao truoc) {_LINK}{_DURATION}", clause)
        elif re.search(r"\b(?:nop|gui|lap yeu cau)\b", clause) and not re.search(
            r"\b(?:luu|bao truoc|xu ly trong|phe duyet trong)\b", clause
        ):
            match = re.search(
                rf"\b(?:trong|cham nhat|truoc|sau|toi da|it nhat|thoi han la) {_DURATION}", clause
            )
    elif kind in (Kind.FEE, Kind.LIMIT, Kind.BENEFIT):
        attrs = _ATTR.findall(clause)
        if not attrs or attrs != _ATTR.findall(q) or len(attrs) > 1:
            return None
        target = attrs[-1]
        match = re.search(rf"\b{target} (?:{_LEAVE} )?{_LINK}{_MONEY}", clause)
    elif kind == Kind.CONTENTS:
        listing = re.search(
            r"\b(?:gom|can co|can nop|kem theo|phai nop|thanh phan|bao ham) (.+)", clause
        )
        if (
            not listing
            or ("ho so" in q or "giay to" in q or "chung tu" in q)
            and not _ITEM.search(listing[1])
        ):
            return None
        if not req.subjects <= set(_SUBJECT.findall(clause[: listing.start()])):
            return None
        if len(re.findall(r"\bho so\b", clause)) > 1 or re.search(
            r"\b(?:luu|khong gom|chua gom)\b", clause
        ):
            return None
        return fact(body, kind, listing[1], "")
    elif kind == Kind.BENEFICIARY:
        if not re.search(rf"\b(?:{_ROLE})\b", clause) or not re.search(
            r"\b(?:duoc|huong|ap dung cho|co quyen|doi tuong|phai|co tham quyen)\b", clause
        ):
            return None
        if (
            " ai " in q
            and " duoc " in q
            and re.search(rf"\b{_LEAVE}\b", q)
            and not re.search(rf"\b(?:duoc|co quyen) {_LEAVE}\b", clause)
        ):
            return None
        return context
    elif kind == Kind.ELIGIBILITY:
        return (
            context
            if re.search(
                r"\b(?:neu|khi|phai|dieu kien la|du|it nhat|toi thieu|chi ap dung cho) \w+", clause
            )
            else None
        )
    elif kind == Kind.PROCEDURE:
        return (
            context
            if re.search(
                r"\b(?:nop|gui|lap|dien|trinh|dang ky|buoc \d+|phe duyet|tiep nhan) \w+", clause
            )
            else None
        )
    elif kind == Kind.EXCEPTION:
        return (
            context
            if re.search(
                r"\b(?:tru khi|ngoai tru|khong ap dung cho|ngoai le(?: \w+){0,4} (?:la|khi|ap dung|cho)) \w+",
                body,
            )
            else None
        )
    else:
        if " luc nao " in q and not re.search(
            r"\b(?:khi|ngay khi|ngay lap tuc|sau khi|truoc khi|vao luc)\b", body
        ):
            return None
        if " ghi nhan nhung gi " in q and not re.search(r"\b(?:gom|ghi nhan|bao ham)\b", body):
            return None
        return context
    if (
        len(
            re.findall(
                _MONEY if kind in {Kind.BENEFIT, Kind.FEE, Kind.LIMIT} else _DURATION, clause
            )
        )
        != 1
        or not match
    ):
        return None
    if req.value and req.value != match["value"]:
        return None
    unit = match["unit"]
    if req.unit and not (unit == req.unit or req.unit == "ngay" and unit.startswith("ngay ")):
        return None
    return fact(body, kind, match["value"], unit)
