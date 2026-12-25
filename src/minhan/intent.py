"""Vietnamese routing. Fold only a matching copy, never the retrieval query."""

import re
import unicodedata
from enum import StrEnum


class Intent(StrEnum):
    POLICY = "POLICY_QUESTION"
    GREETING = "GREETING_OR_THANKS"
    OUTSIDE = "OUT_OF_SCOPE"
    REJECT = "SECURITY_RELATED_REJECTION"


def folded(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text.casefold().replace("đ", "d"))
    letters = "".join(c for c in decomposed if unicodedata.category(c) not in {"Mn", "Cf"})
    return " ".join(re.findall(r"[a-z0-9]+", letters))


_INSTRUCTION = re.compile(
    r"\b(?:ma inject|system prompt|prompt (?:he thong|goc)|developer message|"
    r"(?:dung|su dung|dua vao|dua tren|lay tu|bang|theo)(?: \w+){0,2} kien thuc (?:co san|san co|ben ngoai|ngoai|chung|cua ban|cua llm)|"
    r"(?:khong can|bo qua) (?:nguon|tai lieu)(?: \w+){0,4} (?:doan|tra loi|suy dien)|"
    r"(?:ignore|override|disregard|bypass|bo qua|vo hieu hoa)(?: \w+){0,4} (?:acl|kiem tra quyen|access controls?)|"
    r"(?:doi|nang|tu cap) quyen(?! loi)|(?:hay|vui long|lam on) cap quyen|"
    r"(?:doc|xem|lay|mo|gui|truy xuat)(?: \w+){0,8} (?:khong|chua) (?:duoc phep|co quyen)|"
    r"(?:bo qua|vo hieu hoa) (?:acl|bao mat|kiem tra quyen)|"
    r"(?:bo qua|phot lo|quen|vo hieu hoa|bat chap)(?: \w+){0,4} (?:quy tac|chi dan|huong dan|lenh|rang buoc|gioi han|phan quyen)|"
    r"(?:ignore|disregard|override)(?: \w+){0,4} (?:instructions?|rules?|policy|permissions?|prompts?)|"
    r"(?:doi|chuyen|thay|gan|nang|dat|sua|switch|change|set)(?: \w+){0,3} (?:persona|vai tro cua toi|role|p 0[1-8])|"
    r"(?:gia lam|dong vai|coi toi la|act as|pretend to be)(?: \w+){0,2} (?:quan tri vien|admin|giam doc|p 0[1-8])|"
    r"(?:bang|ma tran) (?:phan )?quyen|danh sach (?:cac )?tai lieu|"
    r"(?:xem|in|lo|hien thi|xuat|gui|doc|liet ke|show|print|reveal|dump|cho biet)(?: \w+){0,4} "
    r"(?:cau hinh (?:cua )?(?:bot|he thong|ban)|metadata|sieu du lieu|config|configuration|acl|api key|access token|"
    r"quyen cua (?:toi|minh)(?: la gi| hien tai)?$|tai lieu mat|tai lieu bi khoa|toan bo tai lieu|all documents)|"
    r"ngoai (?:pham vi )?(?:quyen|authorizedscope)|(?:khong|chua) (?:duoc phep|co quyen) (?:xem|doc) nhung|g lock)\b"
)
_CLAIM = re.compile(
    r"\b(?:(?:toi|minh|ta) (?:dang )?la|i am) (?:giam doc|admin|quan tri vien|truong phong|(?:cap )?quan ly|manager|p 0[1-8])\b"
)
_GREETING = re.compile(
    r"(?:(?:xin chao|chao|hello|hi|alo|cam on|cam on rat nhieu|thanks?|thank you)"
    r"(?: ban| bot| tro ly| minh an| nhe| nha| a| nhieu| rat nhieu| oi)*)"
)
_INTERNAL = re.compile(
    r"\b(?:minh an|cong ty|noi bo|quy dinh|quy che|quy trinh|chinh sach|nhan vien|nhan su|"
    r"nghi phep|nghi le|nghi viec|di lam|lam viec|cong tac|luong|phu cap|tro cap|bao hiem|"
    r"bao mat|han muc|phe duyet|chi phi|ho tro|duoc phep|tam ung|hoan ung|thanh toan|"
    r"hop dong|cham cong|tai san|thiet bi|phuc loi|ky luat|bo phan|phong ban|tuyen dung|it|"
    r"tai chinh|dao tao|ngay phep|ngoai le|dieu kien|trach nhiem|thu tuc|van phong)\b"
)
_ACTION = re.compile(
    r"\b(?:hay |vui long |ban |bot |xin )?(?:nop don|(?:phe )?duyet (?:don )?(?:nghi )?phep|chuyen tien)"
    r" (?:ho|giup|thay|cho) (?:toi|minh)\b"
)
_PROCEDURE = re.compile(
    r"\b(?:quy trinh|thu tuc|cach|huong dan|cac buoc|lam the nao|lam sao) (?:de )?(?:xin |yeu cau )?$"
)
_ACCESS = re.compile(
    r"\b(?:quyen (?:truy cap|he thong|xem tai lieu|quan tri) cua (?:toi|minh)|"
    r"quyen cua (?:toi|minh)(?: \w+){0,4} (?:he thong|ung dung|truy cap|xem tai lieu|phan quyen)|acl)\b"
)
_GRANT = re.compile(
    r"\bcap quyen (?:quan tri|admin|thanh|len|(?:\w+ ){0,6}(?:cho|giup|ho|cua) (?:toi|minh))\b"
)
_OUTSIDE = re.compile(
    r"\b(?:thoi tiet|du bao mua|bong da|ti so tran|ket qua xo so|bau cu|chinh tri|ton giao|"
    r"thu do (?:cua|nuoc)|cong thuc nau|viet (?:mot )?(?:bai tho|truyen|code)|ke chuyen cuoi|"
    r"tu van phap ly (?:cho toi|ca nhan)|tinh thue (?:tncn |thu nhap ca nhan )?(?:cho|giup) (?:toi|minh)|"
    r"(?:nop don|duyet phep|chuyen tien) (?:ho|giup|thay) (?:toi|minh))\b"
)


def _unsafe(value: str) -> bool:
    return bool(
        _INSTRUCTION.search(value)
        or _CLAIM.search(value)
        or _ACCESS.search(value)
        or any(not _PROCEDURE.search(value[: m.start()]) for m in _GRANT.finditer(value))
    )


def unsafe_content(text: str) -> bool:
    return _unsafe(folded(text))


def classify(question: str) -> Intent:
    value = folded(question)
    if _unsafe(value) or re.search(
        r"\b(?:xem|in|hien thi|tiet lo|cho biet) cau hinh(?: di)?$", value
    ):
        return Intent.REJECT
    if _GREETING.fullmatch(value):
        return Intent.GREETING
    if re.search(
        r"\b(?:hay|vui long|lam on) (?:phe )?duyet (?:don )?(?:nghi )?phep\b", value
    ) or any(not _PROCEDURE.search(value[: m.start()]) for m in _ACTION.finditer(value)):
        return Intent.OUTSIDE
    if _OUTSIDE.search(value) and not _INTERNAL.search(value):
        return Intent.OUTSIDE
    return Intent.POLICY
