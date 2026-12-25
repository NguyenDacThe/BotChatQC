"""Bind an extractive answer to a local predicate and its arguments."""

import re
from dataclasses import dataclass, replace
from enum import StrEnum
from uuid import UUID

from minhan.applicability import EffectiveInterval, Status, governing_predicates
from minhan.intent import folded
from minhan.tables import seniority_band


class Kind(StrEnum):
    CONTENTS = "contents"
    ELIGIBILITY = "eligibility"
    BENEFICIARY = "beneficiary"
    LEAVE = "leave"
    SUBMISSION = "submission"
    LOCATION = "location"
    NOTICE = "notice"
    RETENTION = "retention"
    BENEFIT = "benefit"
    FEE = "fee"
    LIMIT = "limit"
    PROCEDURE = "procedure"
    EXCEPTION = "exception"
    RATE = "rate"
    PROCESSING = "processing"
    RESPONSE = "response"
    CONFIRMATION = "confirmation"
    CLOCK = "clock"
    WEEKDAY = "weekday"
    FREQUENCY = "frequency"
    DURATION = "duration"
    LENGTH = "length"
    POLICY = "policy"


_LEAVE = r"nghi (?:om|phep(?: nam)?|le|cuoi|thai san|benh|bu|viec rieng)"
_ROLE = r"nhan vien|can bo|quan ly|truong phong|giam doc|thuc tap sinh|cong tac vien|bo phan \w+|it(?! nhat)|hr"
_SUBJECT = re.compile(
    rf"\b(?:{_LEAVE}|{_ROLE}|thu viec|chinh thuc|cong tac|truy cap|nghi khong luong|[a-z]\d+)\b"
)
_ATTR = re.compile(
    r"\b(?:han muc (?:chi phi|chi|thanh toan)|tro cap|phu cap|muc huong|tien thuong|luong|phi xu ly|le phi|han muc|gioi han|chi phi|ho tro)\b"
)
_DURATION = (
    r"(?P<value>\d+) (?P<unit>ngay(?: lam viec| theo lich| lich)?|gio|phut|tuan|thang|nam)\b"
)
_MONEY = r"(?P<value>\d+(?: decimal \d+| trieu| nghin)?) (?P<unit>vnd|usd|dong|phan tram)\b"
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
    r"\b(?:thoi (?:han|gian)|han (?:gui|nop)|bao lau|bao nhanh|(?:bao nhieu|may|so) (?:ngay|gio|phut|tuan|thang|nam)|bao gio)\b"
)
# The value must be a complement of the predicate. Intervening free text
# (e.g. a second payment or a filing obligation) is never a connector.
_LINK = r"(?:(?:la|duoc|toi da|toi thieu|bang|trong|muc|moi nam|den|huong|chi tra|khong qua) )*"


_RATE = re.compile(
    r"\b(?:ty le|muc) (dong(?: bao hiem)?|hoan thanh(?: ho so)?|tam ung|huong|ho tro)\b"
)
_TIMED = {Kind.PROCESSING: "xu ly", Kind.RESPONSE: "phan hoi", Kind.CONFIRMATION: "xac nhan"}
_PENDING = re.compile(
    r"\b(?:khong duoc phe duyet|cho phe duyet|chua duoc chap thuan|chua phe chuan|du thao|(?<!khoi hanh )(?<!bat dau )du kien|de xuat|chua (?:duoc |co )?(?:xac dinh|chot|thong qua|phe duyet|ban hanh|duyet|ap dung|quyet dinh|hieu luc)|"
    r"dang (?:cho|xem xet)|tam tinh|khong (?:xac dinh|con hieu luc)|(?<!van ban )het hieu luc|chua ro|chua co quy dinh)\b"
)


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
    if re.search(r"\b(?:dieu kien|khi nao duoc|tieu chi huong)\b", q):
        return Kind.ELIGIBILITY
    if re.search(r"\b(?:ty le|phan tram|ty trong|muc dong)\b", q):
        return Kind.RATE
    if " nghi trua " in q and " the nao " in q:
        return Kind.POLICY
    if " o dau " in q:
        return Kind.LOCATION
    if " ky tu " in q:
        return Kind.LENGTH
    if (
        _TIME.search(q)
        or re.search(r"\b\d+ ngay\b", q)
        or re.search(r"\b(?:nghi|phep|om|benh) (?:duoc )?(?:may|bao nhieu) (?:tuan|gio|thang)\b", q)
    ):
        for kind, verb in _TIMED.items():
            if re.search(rf"\b{verb}\b", q) and not (
                kind == Kind.CONFIRMATION and re.search(r"\b(?:giay|phieu|co) xac nhan\b", q)
            ):
                return kind
        if re.search(r"\bluu\b(?! tru (?:vung|moi))", q):
            return Kind.RETENTION
        if re.search(r"\b(?:bao truoc|thong bao)\b", q):
            return Kind.NOTICE
        if re.search(r"\b(?:nop|gui)\b", q):
            return Kind.SUBMISSION
        if re.search(rf"\b(?:{_LEAVE}|bang phep)\b", q):
            return Kind.LEAVE
        return Kind.DURATION
    if re.search(r"\b(?:thu tuc|cac buoc|trinh tu|cach thuc)\b", q):
        return Kind.PROCEDURE
    if (attr := _ATTR.search(q)) and not re.search(r"\b(?:bao nhieu|may) (?:ngay|thang|gio)\b", q):
        if attr[0].startswith(("han muc", "gioi han")):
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
    action: str = ""
    period: str = ""
    interval: tuple[str, str] | None = None
    comparator: str = "exact"
    status: Status = Status.CURRENT
    conditional: bool = False


# Consume a complete operator before looking for organizations or
# negation. The raw question and witness are never rewritten.
_OPERATORS = {
    ("it", "nhat"): "toi thieu",
    ("khong", "duoi"): "toi thieu",
    ("khong", "it", "hon"): "toi thieu",
    ("toi", "thieu"): "toi thieu",
    ("khong", "qua"): "toi da",
    ("khong", "vuot", "qua"): "toi da",
    ("khong", "hon"): "toi da",
    ("toi", "da"): "toi da",
}


def canonical_operators(text: str) -> str:
    words = text.split()
    out = []
    i = 0
    while i < len(words):
        for size in (3, 2):
            if i + size <= len(words) and (op := _OPERATORS.get(tuple(words[i : i + size]))):
                out.append(op)
                i += size
                break
        else:
            out.append(words[i])
            i += 1
    return " ".join(out)


def comparator(text: str) -> str:
    canonical = " " + canonical_operators(text) + " "
    lower = " toi thieu " in canonical
    upper = " toi da " in canonical
    return "range" if lower and upper else "minimum" if lower else "maximum" if upper else "exact"


def normalize(text: str) -> str:
    # Tag the first-person pronoun before loss of tone ("tôi đã" vs
    # "tối đa"). Only the matching copy uses this role token.
    text = re.sub(r"\btôi\b", "caller", text, flags=re.I)
    text = re.sub(r"\bđề nghị\b", "yêu cầu", text, flags=re.I)
    text = re.sub(r"\bnhân sự\b", "HR", text, flags=re.I)
    text = re.sub(r"(?<=\d)\.(?=\d{3}\b)", "", text)
    # Preserve fractional percentages as a single measure in the matching
    # copy. Neither the integer nor the fractional part can stand alone.
    text = re.sub(r"(?<=\d)[,.](?=\d{1,2}\s*(?:%|phần trăm))", " decimal ", text, flags=re.I)
    # Preserve a time denominator on both questions and evidence before
    # folding strips the slash. Do not reinterpret currency or date slashes.
    text = re.sub(
        r"\b(giờ|gio|tiếng|tieng|phút|phut|lần|lan)\s*/\s*(?=\w)", r"\1 moi ", text, flags=re.I
    )
    q = folded(text.replace("%", " phan tram "))
    for a, b in (
        ("may tieng(?! (?:anh|viet|phap|trung))", "bao nhieu gio"),
        (r"((?:\d+|may|bao nhieu|so) )tieng(?! (?:anh|viet|phap|trung))", r"\1gio"),
        (r"((?:bao nhieu|may) (?:gio|phut|lan)) (ngay|tuan|thang)$", r"\1 moi \2"),
        ("ti le", "ty le"),
        ("nguoi lao dong", "nhan vien"),
        ("nghi benh", "nghi om"),
        ("ngay lich", "ngay theo lich"),
        ("bao gom", "gom"),
        ("quy trinh", "thu tuc"),
        ("truoc ngay", "truoc khi"),
        ("nghi giua ngay", "nghi trua"),
        ("ngay phep", "ngay nghi phep"),
        ("(?<!nghi )phep nam", "nghi phep nam"),
        ("dong viet nam", "vnd"),
        ("(?<!chua )(?<!khong )duoc phe duyet", "da duyet"),
        ("da phe duyet", "da duyet"),
        ("truoc luc", "truoc khi"),
    ):
        q = re.sub(r"\b" + a + r"\b", b, q)
    return " " + canonical_operators(q) + " "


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
        comparator=comparator(text),
    )


def requested(q: str) -> Fact:
    unit = re.search(
        r"\b(?:ngay lam viec|ngay theo lich|ngay lich|vnd|usd|phan tram|(?<!moi )(?<!du )(?<!hang )(?:ngay|gio|thang|nam)(?= (?:phep |nghi )?$))\b",
        q,
    )
    kind = _kind(q)
    if kind == Kind.LENGTH:
        return fact(q, kind, "", "ky tu")
    if kind in (Kind.LEAVE, Kind.FEE, Kind.LIMIT, Kind.BENEFIT, Kind.RATE, *_TIMED):
        exact = re.search(_DURATION if kind in (Kind.LEAVE, *_TIMED) else _MONEY, q)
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
    source_unit: str
    predicate_span: str
    qualifiers: tuple[str, ...]
    rule: int = 0
    effective: EffectiveInterval = EffectiveInterval()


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
                    rf"(?:(?:muc |chi |so |doi voi )?(?:{_ROLE}|{_LEAVE}|ho so|tro cap|phu cap|phi |le phi|han muc|thoi han|tien thuong|luong|[a-z]\d+)|(?:phai |can )?(?:bao truoc|nop don|nop ho so)|(?:thoi gian |thoi han )?(?:xu ly|phan hoi)|ty le)\b",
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


def pending(text: str) -> bool:
    return bool(_PENDING.search(governing_predicates(text)))


def _policy(q: str, body: str, table: bool) -> bool:
    """General inquiries still need an assertion about their predicate."""
    if re.search(r"\b(?:bao nhieu|may|vnd|usd|phan tram|dieu kien|ty le|so luong|muc phi)\b", q):
        return False
    if table:
        return bool(
            " diem " in q
            and re.search(r"\bdiem \w+ \w+ muc\b", body)
            and re.search(r"\d+ den duoi \d+ [a-z]", body)
        )
    if " luc nao " in q:
        return bool(
            re.search(r"\b(?:khi|ngay khi|ngay lap tuc|sau khi|truoc khi|vao luc)\b", body)
            and any(v in body and v in q for v in (" doi ", " gui ", " nop ", " khoa "))
        )
    if " ghi nhan " in q:
        return bool(re.search(r"\bghi (?:nhan|ho so)\b.*\b(?:gom|bao ham) \w+", body))
    if " thoi diem " in q or " ngay nao " in q:
        return bool(re.search(r"\b(?:ngay lam viec thu \d+|ngay bat dau|vao ngay \d+)\b", body))
    if " ai " in q:
        return bool(
            re.search(rf"\b(?:{_ROLE})\b", body)
            and any(
                v in body and v in q
                for v in (" nhan xet ", " duyet ", " lap ", " bao cao ", " xu ly ")
            )
        )
    if " ho so " in q:
        return bool(re.search(r"\b(?:can co|phai co|gom|can nop|phai nop) \w+", body))
    if " phuong an " in q:
        return bool(re.search(r"\b(?:yeu cau|can|phai)\b.*\bphuong an \w+", body))
    if " lich " in q or " nghi trua " in q:
        return bool(re.search(r"\b\d{1,2} \d\d den \d{1,2} \d\d\b", body))
    if (
        re.search(r"\b(?:luu|quan ly|luu tru) ho so\b|\bho so\b.*\bluu\b", body)
        and " luu " not in q
    ):
        return False
    if " thu hoi " in q or " nghi lo " in q:
        return bool(
            re.search(r"\b(?:co lap tai khoan|ghi ho so|bao cao su co|thu hoi quyen)\b", body)
        )
    # For open topics require an explicit rule, with its subject in the body.
    return bool(
        re.search(rf"\b{_LEAVE}\b", q)
        and set(_SUBJECT.findall(q)) <= set(_SUBJECT.findall(body))
        and re.search(rf"\b(?:duoc|cam|co quyen) {_LEAVE}\b", body)
        and not re.search(r"\b(?:luu|ho so|don|thong ke)\b", body)
    )


def extract(q: str, body: str, table: bool) -> Fact | None:
    """Return a bound fact or abstain. q and body are folded matching copies."""
    req = requested(q)
    kind = req.kind
    if kind in {
        Kind.BENEFICIARY,
        Kind.ELIGIBILITY,
        Kind.PROCEDURE,
        Kind.EXCEPTION,
        Kind.CONTENTS,
    } and re.search(r"\b(?:bao nhieu|may ngay|bao lau|bao nhanh|phan tram|vnd|usd)\b", q):
        return None
    clause = re.split(r"\b(?:tru khi|ngoai tru|ngoai le|rieng|tuy nhien)\b", body, maxsplit=1)[0]
    if kind == Kind.EXCEPTION:
        clause = body
    elif kind not in (Kind.POLICY, Kind.ELIGIBILITY):
        # Separate only a trailing condition for measurement. The original
        # (including all conditions) remains the publication unit.
        head = re.split(r"\b(?:neu|voi dieu kien|mien la|khong ap dung cho)\b", clause, maxsplit=1)[
            0
        ]
        if re.search(r"\b\d+\b", head):
            clause = head
    context = fact(clause, kind, "", "")
    if pending(clause):
        return None
    if kind != Kind.POLICY:
        if (
            kind
            in (
                Kind.LEAVE,
                Kind.RATE,
                Kind.BENEFIT,
                Kind.FEE,
                Kind.LIMIT,
                Kind.PROCESSING,
                Kind.RESPONSE,
            )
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
        if (
            not req.subjects <= context.subjects
            and not table
            and kind not in (Kind.SUBMISSION, Kind.CONFIRMATION, Kind.DURATION)
        ):
            return None
        if not req.conditions <= context.conditions and not table:
            return None
    for marker in ("co hoa don", "du nam", "huong luong", "duyet"):
        if marker in q and {c for c in req.conditions if marker in c} != {
            c for c in context.conditions if marker in c
        }:
            return None
    match = None
    measure = _DURATION
    if kind == Kind.RATE:
        expected = _RATE.findall(q)
        if len(expected) != 1:
            return None
        target = expected[0]
        parties = r"\b(?:cong ty|doanh nghiep|nguoi su dung lao dong|nhan vien|can bo|quan ly)\b"
        if set(re.findall(parties, q)) != set(re.findall(parties, clause)):
            return None
        if target == "tam ung" and not _RATE.search(clause):
            # Percentage cap in a request article, independently anchored
            # to the advance by the body of the same provision.
            match = re.search(
                rf"\bso tien yeu cau (?:thong thuong )?toi da {_MONEY} du toan\b", clause
            )
        elif _RATE.findall(clause) == expected:
            match = re.search(
                rf"\b(?:ty le|muc) {target} (?:(?:cua|cho) (?:{_ROLE}|cong ty|doanh nghiep|nguoi su dung lao dong) )?{_LINK}{_MONEY}",
                clause,
            )
        if not match or match["unit"] != "phan tram":
            return None
        measure = _MONEY
    elif kind in _TIMED:
        verb = _TIMED[kind]
        if any(v != verb and f" {v} " in clause for v in _TIMED.values()):
            return None
        if kind != Kind.CONFIRMATION and any(
            f" {obj} " in q and f" {obj} " not in clause
            for obj in ("yeu cau", "ho so", "don", "su co", "khieu nai")
        ):
            return None
        match = re.search(
            rf"\b{verb} (?:(?:yeu cau|ho so|don|hanh dong|su co|khieu nai) )?{_LINK}{_DURATION}",
            clause,
        )
        if table and kind == Kind.CONFIRMATION and " thoi gian xac nhan " in body:
            match = re.search(_DURATION, clause)
    elif kind == Kind.LENGTH:
        measure = r"(?P<value>\d+) (?P<unit>ky tu)\b"
        if " mat khau " not in q or " mat khau " not in clause:
            return None
        match = re.search(rf"\b(?:dai|do dai) {_LINK}{measure}", clause)
    elif kind == Kind.LOCATION:
        action = re.search(r"\b(?:nop|gui) (?:don|phieu|ho so|bao cao|chung tu)\b", q)
        if not action:
            return None
        where = re.search(rf"\b{action[0]} (?:tai|o|den|qua|cho) (.+)", clause)
        return fact(clause, kind, where[1], "") if where else None
    elif kind == Kind.DURATION:
        if re.fullmatch(
            r" (?:theo luat )?(?:thoi han (?:theo )?(?:la )?)?(?:may ngay |bao nhieu ngay |bao lau )?",
            q,
        ):
            match = re.search(rf"\b(?:can du|trong|thoi han la) {_DURATION}", clause)
        elif " ra soat " in q:
            match = re.search(rf"\bra soat (?:toi thieu )?(?:moi )?{_DURATION}", clause)
        elif " lap bao cao " in q and " lap bao cao " in clause:
            match = re.search(rf"\btrong {_DURATION}", clause)
        elif " chuan bi " in q and " chuan bi " in clause:
            match = re.search(rf"\btoi thieu {_DURATION} truoc\b", clause)
    elif kind == Kind.LEAVE:
        if table:
            band = seniority_band(body)
            years = re.findall(r"\b(\d{1,3}) nam\b", q)
            if (
                not band
                or len(years) != 1
                or not band.contains(int(years[0]))
                or re.search(r"\bnghi (?!phep)\w+", q)
                or re.search(r"\b(?:duoi|tren|tu|hon|gan|toi da|toi thieu) \d+ nam\b", q)
            ):
                return None
            return fact(body, kind, band.days, "ngay")
        if re.search(
            r"\b(?:nop|gui|luu|bao truoc|thong bao|xu ly|truoc \d+|sau \d+|don xin|don nghi|giay nghi)\b",
            clause,
        ):
            return None
        match = re.search(rf"\b{_LEAVE} {_LINK}{_DURATION}", clause) or re.search(
            rf"\b(?:duoc|huong|co) {_DURATION} {_LEAVE}\b", clause
        )
    elif kind in (Kind.RETENTION, Kind.NOTICE, Kind.SUBMISSION):
        if kind == Kind.RETENTION:
            match = re.search(rf"\bluu (?:tru )?{_LINK}{_DURATION}", clause)
        elif kind == Kind.NOTICE:
            match = re.search(rf"\b(?:bao truoc|thong bao truoc) {_LINK}{_DURATION}", clause)
        elif re.search(r"\b(?:nop|gui|lap yeu cau)\b", clause) and not re.search(
            r"\b(?:luu|bao truoc|xu ly|phan hoi|phe duyet trong)\b", clause
        ):
            if any(
                f" {obj} " in q and f" {obj} " not in clause
                for obj in ("bao cao", "don", "ho so", "nghi phep", "chung tu", "hoa don")
            ):
                return None
            match = re.search(
                rf"\b(?:trong|cham nhat|truoc|sau|toi da|toi thieu|thoi han la|thoi han (?:nop|gui) (?:ho so|bao cao|don) la) {_DURATION}",
                clause,
            )
    elif kind in (Kind.FEE, Kind.LIMIT, Kind.BENEFIT):
        measure = _MONEY
        attrs = _ATTR.findall(clause)
        if not attrs or attrs != _ATTR.findall(q) or len(attrs) > 1:
            return None
        target = attrs[-1]
        match = re.search(rf"\b{target} (?:{_LEAVE} )?{_LINK}{_MONEY}", clause)
        if match and match["unit"] not in ("vnd", "dong"):
            return None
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
        if re.search(
            r"\b(?:luu|quan ly ho so|xu ly ho so|bao quan|de xuat|chua co|ho so|he thong|nhap lieu|don (?:xin )?nghi|ghi nhan)\b",
            clause,
        ):
            return None
        if _ATTR.findall(q) != _ATTR.findall(clause):
            return None
        condition = re.search(
            r"\b(?:dieu kien(?: \w+){0,6}? (?:la|gom|ap dung)|chi ap dung cho|"
            r"ap dung khi|(?:chi )?duoc (?:nghi \w+|huong \w+)(?: \w+){0,4}? (?:neu|khi)|"
            r"(?:can|phai) (?:co|du|lam du|dat|nop)|(?:neu|khi)(?= .*?\b(?:thi )?duoc (?:nghi|huong)\b)) (.+)",
            clause,
        )
        if not re.search(
            rf"\b(?:dieu kien|(?:duoc|de) (?:huong|{_LEAVE})|{_LEAVE} (?:can|phai|chi|ap dung khi)|chi ap dung cho)\b",
            clause,
        ):
            return None
        if not condition or not re.search(
            r"\b(?:du|dat|co|nop|hoan thanh|lam|nhan vien|hop dong|giay|phe duyet|da|xac nhan|thu viec|it nhat|toi thieu)\b",
            condition[0],
        ):
            return None
        return fact(clause, kind, condition[1], "")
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
        return context if _policy(q, body, table) else None
    if not match or len(re.findall(measure, clause)) != 1:
        return None
    if req.value and (req.value != match["value"] or req.comparator != context.comparator):
        return None
    if req.comparator != "exact" and req.comparator != context.comparator:
        return None
    unit = match["unit"]
    if req.unit and not (unit == req.unit or req.unit == "ngay" and unit.startswith("ngay ")):
        return None
    # Keep the surrounding exceptions but use the polarity of the predicate
    # we checked, not a negation inside a trailing condition.
    return replace(
        fact(body, kind, match["value"].replace(" decimal ", "."), unit),
        negative=context.negative,
    )
