"""Resolve the status of a rule inside an already authorized source unit."""

import re
from dataclasses import dataclass
from datetime import date
from enum import StrEnum

from minhan.intent import folded


class Status(StrEnum):
    CURRENT = "current"
    HISTORICAL = "historical"
    REVOKED = "revoked"
    PROPOSED = "proposed"
    INAPPLICABLE = "inapplicable"
    EXAMPLE = "example"
    UNKNOWN = "unknown"


_EXAMPLE = re.compile(
    r"\b(?:vi du(?! phan loai)|minh hoa|gia su|gia dinh rang|tinh huong mau|"
    r"(?:tinh chat|mang tinh|la|tinh huong|truong hop|kich ban) gia dinh)\b"
)
_USE = re.compile(
    r"\b(?:khong|chua) (?:con |duoc |the )*(?:dung|su dung|ap dung|lam (?:can cu|co so))"
    r"(?= (?:de|trong thuc te|vao thuc te|cho ho so|giai quyet|xu ly)|$)"
)
_NEGATED = re.compile(r"\b(?:chua|khong)(?: (?:he|tung|bi|duoc))* $")
_DOUBLE = re.compile(r"\bkhong (?:phai (?:la )?)?(?:khong|chua)\b")
_HISTORY = re.compile(
    r"\b(?:truoc day|truoc kia|tung duoc|(?:quy dinh|chinh sach|muc|che do) (?:cu|truoc day))\b"
)
_REMOVED = re.compile(
    r"\b(?:bai bo|huy bo|bi huy|da huy|bi thu hoi|da thu hoi|"
    r"(?:bi|duoc|da) thay the|ngung (?:ap dung|thi hanh)|dinh chi|"
    r"khong con (?:duoc )?(?:ap dung|hieu luc|thi hanh|gia tri|su dung)|"
    r"(?<!van ban )het hieu luc|mat hieu luc)\b"
)
_PROPOSAL = re.compile(
    r"\b(?:du thao|de xuat|chua (?:co |duoc )?(?:hieu luc|ap dung|ban hanh|phe duyet)|se co hieu luc|cho phe duyet)\b"
)
_UNCERTAIN = re.compile(
    r"\b(?:chua ro|chua xac dinh|khong phai (?:la )?(?:quy dinh|chinh sach)|chi (?:mang tinh )?tham khao|chua the xac nhan)\b"
)
_RESET = re.compile(
    r"^(?:(?:con|nhung) )?(?:hien nay|hien tai|quy dinh hien hanh|muc hien hanh|theo quy dinh hien hanh|chinh sach hien hanh)\b"
)
_BREAK = re.compile(
    r"(?<=[.!?;])\s+|,\s+(?=(?:hiện nay|hiện tại|ví dụ|quy định hiện hành)\b)", re.I
)


# Bind a statement about a prior rule to its predicate, not to the
# document's release date. Unknown restrictions on use cannot be read
# as permission. A named exception is kept in the rendered assertion.
_REFERENCE = re.compile(
    r"\b(?:muc|so lieu|con so|quy dinh|dieu khoan|quyen loi|thong tin|noi dung|chinh sach|dinh muc) "
    r"(?:nay|tren|neu tren|do|vua neu)\b"
)
_PURPOSE = re.compile(
    r"\b(?:chi (?:la |de |dung cho |dung de |phuc vu )?|duy nhat |danh rieng cho |phuc vu |nham |(?:su )?dung de |de )"
    r"(?:dien tap|mo phong|thu nghiem|thuc hanh|huan luyen|dao tao|tham khao|vi du|minh hoa)\b"
)
_ASSERTED = re.compile(
    r"^(?:(?:van|dang|da|duoc|co|tiep tuc|se|hien|chi|la) )*"
    r"(?:ap dung|hieu luc|thi hanh|bat buoc|co gia tri|duoc huong|yeu cau|quy dinh|danh cho)\b"
)
_DENIAL = re.compile(
    r"\b(?:khong|chua) (?:duoc |con |the )*(?:su dung|dung|ap dung|thi hanh|co gia tri)\b"
)
_EXCLUDED_GROUP = re.compile(
    r"^cho (?:nhan vien|nguoi lao dong|quan ly|giam doc|thuc tap sinh|cong tac vien|nguoi|doi tuong|lao dong|truong phong|bo phan|nhom|truong hop (?:khong|chua|co))\b"
)


def _governing_status(text: str) -> Status | None:
    # A regulated activity can itself be training or testing. Only a
    # purpose predicate governing the datum can make it illustrative.
    if _PURPOSE.search(text) and not re.match(
        r"^(?:chi phi|phu cap|tro cap|ho tro|ngan sach) ", text
    ):
        return Status.EXAMPLE
    for denial in _DENIAL.finditer(text):
        target = text[denial.end() :].strip()
        if (
            denial[0].endswith("dung")
            and not denial[0].endswith("ap dung")
            and target
            and not (
                _REFERENCE.search(text[: denial.start()])
                or target.startswith(("de ", "cho ", "lam ", "trong ", "vao "))
            )
        ):
            # A business prohibition with its own object is not a denial of
            # the surrounding rule (e.g. do not use personal information).
            continue
        if not _EXCLUDED_GROUP.match(target) and not target.startswith(("neu ", "khi ")):
            return Status.INAPPLICABLE
    for ref in _REFERENCE.finditer(text):
        predicate = text[ref.end() :].strip()
        if _DENIAL.match(predicate) or _ASSERTED.match(predicate):
            continue
        if re.match(
            r"(?:chua|khong) (?:he |tung |bi )*(?:huy|bai bo|thu hoi|dinh chi|het hieu luc)\b",
            predicate,
        ):
            continue
        if predicate and not predicate[0].isdigit():
            return Status.UNKNOWN
    return None


def governing_predicates(text: str) -> str:
    """An excluded class of expired inputs is not a revocation predicate."""
    return re.sub(
        r"\bkhong (?:su )?dung (?:bieu mau hoac )?(?:phien ban|van ban|bieu mau|chung tu) (?:da )?het hieu luc\b",
        "loai tru dau vao",
        text,
    )


# A clause that predicates something of the rule itself needs a positive
# interpretation. Its object (a test, a course, etc.) is immaterial.
_META_SUBJECT = re.compile(
    r"^(?:day|do (?=la |chi |khong )|no|(?:quy dinh|muc|dieu khoan|thong tin|so lieu|noi dung|du lieu|quyen loi)"
    r" (?:nay|do|tren|vua neu|noi tren|neu tren))\b"
)
_SCOPE = re.compile(
    r"^(?:(?:chi|van|dang|tiep tuc|duoc|da|hien) )*"
    r"(?:(?:ap dung|danh) (?:cho|khi|neu|doi voi|tu|den)|co hieu luc|co gia tri thi hanh|"
    r"la (?:quy dinh|chinh sach) hien hanh|la (?:dieu khoan|quy dinh) co hieu luc|hieu luc|bat buoc)\b"
)
_NOT_WITHDRAWN = re.compile(
    r"^(?:quy dinh )?(?:chua|khong) (?:he |tung |bi )*(?:huy bo|bai bo|thu hoi|dinh chi|het hieu luc)$"
)
_CONDITION = re.compile(
    r"^(?:dieu kien|doi tuong|doi voi|neu|khi|voi dieu kien|phai|can|yeu cau|mien la|"
    r"bao truoc|ngoai le|ngoai tru|tru khi|rieng|khong ap dung cho|nhom nay khong duoc|"
    r"phai nop|gioi han|nhan vien phai|hien nay|theo quy dinh)\b"
)


# An entitlement can be limited to people, employment categories or
# departments. A restriction to a purpose is not a beneficiary.
_AUDIENCE = re.compile(r"\b(?:ap dung|danh) (?:cho|doi voi) (?=(?P<target>.+))")
_BENEFICIARY = re.compile(
    r"^(?:(?:moi|cac|toan bo|tat ca|nhom) )*"
    r"(?:nhan vien|nguoi lao dong|nguoi tham gia|hoc vien|can bo|quan ly|truong phong|"
    r"giam doc|cong tac vien|thuc tap sinh|bo phan|phong|doi tuong|lao dong|[a-z]\d+)\b"
)


def _governs(clause: str) -> bool:
    head = _META_SUBJECT.match(clause)
    predicate = clause[head.end() :].strip() if head else clause
    if _SCOPE.match(predicate) or _NOT_WITHDRAWN.fullmatch(predicate):
        return True
    if _DENIAL.match(predicate) and predicate.startswith("khong ap dung cho "):
        return True
    if head or predicate.startswith("chi "):
        # 'chi' may be a payment predicate with a business object.
        return not head and bool(
            re.match(
                r"chi (?:phi|tra|tieu|tien|ho|theo|cho|(?:thuc hien|duoc) (?:khi|sau|neu))\b",
                predicate,
            )
        )
    return True


def status(text: str) -> Status:
    """Screen for disqualifying status. CURRENT alone never proves a grant."""
    text = governing_predicates(text)
    if _DOUBLE.search(text):
        return Status.UNKNOWN
    for change in _REMOVED.finditer(text):
        if _NEGATED.search(text[: change.start()]):
            # Negating a withdrawal is not evidence of a grant. A separate
            # predicate and a valid document version are still required.
            if change[0].startswith(("khong ", "da ")):
                return Status.UNKNOWN
            continue
        return Status.REVOKED
    if _USE.search(text):
        return Status.INAPPLICABLE
    if _PROPOSAL.search(text):
        return Status.PROPOSED
    if _EXAMPLE.search(text):
        return Status.EXAMPLE
    if _UNCERTAIN.search(text):
        return Status.UNKNOWN
    if governing := _governing_status(text):
        return governing
    if not _governs(text.strip()):
        return Status.UNKNOWN
    if _HISTORY.search(text):
        return Status.HISTORICAL
    return Status.CURRENT


def requested_status(q: str) -> Status:
    if _EXAMPLE.search(q):
        return Status.EXAMPLE
    if _HISTORY.search(q) or " ban cu " in q:
        return Status.HISTORICAL
    return Status.CURRENT


@dataclass(frozen=True)
class Rule:
    text: str
    status: Status

    def supports(self, span: str, *, grant: bool, day: date | None) -> bool:
        """A typed predicate and all governing clauses must belong to this rule."""
        if not span.strip() or span not in self.text or self.status == Status.UNKNOWN:
            return False
        if self.status != Status.CURRENT:
            return True  # caller must explicitly request that status
        if grant:
            for audience in _AUDIENCE.finditer(folded(self.text)):
                if not _BENEFICIARY.match(audience["target"]):
                    return False
        for clause in _BREAK.split(self.text):
            words = folded(clause)
            if not _governs(words):
                return False
            if grant and span not in clause and clause not in span and words:
                tail = _META_SUBJECT.sub("", words).strip()
                if not (
                    _CONDITION.match(tail)
                    or _SCOPE.match(tail)
                    or _NOT_WITHDRAWN.fullmatch(tail)
                    or re.fullmatch(r"(?:chi phi|le phi|phi xu ly) (?:la )?\d+ (?:vnd|dong)", tail)
                ):
                    return False
        # Restrictions inside the same sentence have the same authority.
        for part in re.split(r"[,;]|\b(?:nhưng|nhung|tuy nhiên|tuy nhien)\b", self.text):
            if not _governs(folded(part)):
                return False
        for boundary in re.finditer(
            r"(?:hiệu lực|áp dụng) (từ|đến)(?: ngày)? (\d{1,2})/(\d{1,2})/(\d{4})", self.text, re.I
        ):
            try:
                cut = date(int(boundary[4]), int(boundary[3]), int(boundary[2]))
            except ValueError:
                return False
            if not day or (day < cut if boundary[1].casefold() == "từ" else day > cut):
                return False
        return True


def rules(heading: str, text: str) -> list[Rule]:
    """Only independent assertions may break scope. Attach trailing disclaimers
    to the preceding rule, even if they contain no number or business noun.
    """
    inherited = status(folded(heading))
    groups: list[str] = []
    start = 0
    for boundary in _BREAK.finditer(text):
        candidate = folded(_BREAK.split(text[boundary.end() :], maxsplit=1)[0])
        # A leading scope clause is still binding on an otherwise current
        # assertion. Never split on "currently" alone.
        preceding = folded(text[start : boundary.start()])
        new_rule = (_RESET.search(candidate) and status(preceding) != Status.CURRENT) or (
            status(candidate) != Status.CURRENT
            and re.search(r"\b\d+\b", candidate)
            and re.match(
                r"(?:vi du|minh hoa|gia su|du thao|de xuat|truoc day|quy dinh cu|theo quy dinh cu)\b",
                candidate,
            )
        )
        if new_rule:
            groups.append(text[start : boundary.start()])
            start = boundary.end()
    groups.append(text[start:])
    result = []
    for t in groups:
        local = status(folded(t))
        if inherited != Status.CURRENT:
            local = inherited if local in (Status.CURRENT, inherited) else Status.UNKNOWN
        result.append(Rule(t, local))
    return result
