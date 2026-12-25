"""Resolve the status of a rule inside an already authorized source unit."""

import re
from dataclasses import dataclass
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


def status(text: str) -> Status:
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
