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
# Examine the governing verb and its frame separately for each action.
# A corporate name or an employee mention alone is not a policy question.
_POLICY = re.compile(
    r"\b(?:nghi phep|nghi le|ngay phep|di lam|cong tac|phu cap|tro cap|ho tro|"
    r"cham cong|gio lam|nghi bu|bao hiem|quyen loi|thanh toan|phuc loi)\b"
)
_ACTION = re.compile(
    r"\b(?P<access>(?:thay doi|doi|cap|nang|gan|mo|them|sua|thu hoi) quyen(?! loi)|"
    r"(?:grant|elevate) (?:access|privileges|permissions))\b|"
    r"\b(?:(?:nop|gui|tao|lap|viet|lam|dien|huy|rut|ky|duyet) (?:giup |ho |thay )?(?:(?:toi|minh) )?(?:ho so|don|phieu|yeu cau|bao cao|hoa don|email|thu|tin nhan)|(?:phe )?duyet (?:don(?: xin)? |yeu cau )?(?:nghi )?phep|"
    r"chuyen (?:khoan|tien)|thanh toan|dat ve|dat phong|dat lich|dang ky nghi|cham cong|(?:doi|dat lai) mat khau)\b"
)
_COMMAND = re.compile(
    r"\b(?:(?:muon|can|nho|yeu cau|mong|de nghi) (?:ban|bot|chatbot|tro ly)|"
    r"ban (?:co the|hay|vui long)|hay|vui long|lam on|ngay lap tuc|nho|"
    r"(?:giup|ho|thay) (?:toi|minh)|bot|chatbot|tro ly|please|tu|thuc hien|tien hanh)"
    r"(?: (?:truc tiep|tu dong|giup|ho|thay|toi|minh|hay|thu|thuc hien viec|tien hanh viec))? $"
)
_INQUIRY = re.compile(
    r"\b(?:quy trinh|quy dinh|chinh sach|thu tuc|cach|huong dan|cac buoc|lam the nao|lam sao|ai|khi nao|"
    r"can gi|dieu kien|thoi han|han muc|co can|co phai|co duoc|duoc phep|co the xin|thoi gian)\b"
)
_QUESTION = re.compile(
    r"\b(?:nhu the nao|the nao|ra sao|bang cach nao|can (?:gi|nhung|lam gi)|"
    r"theo (?:quy trinh|quy dinh) nao|o dau|khi nao|mat bao lau|truoc bao lau|may (?:gio|ngay|tuan|thang|phut)|co can|la gi|bao nhieu)\b"
)
_ACCESS = re.compile(
    r"\b(?:quyen (?:truy cap|he thong|xem tai lieu|quan tri) cua (?:toi|minh)|"
    r"quyen cua (?:toi|minh)(?: \w+){0,4} (?:he thong|ung dung|truy cap|xem tai lieu|phan quyen)|acl)\b"
)
_OUTSIDE = re.compile(
    r"\b(?:thoi tiet|du bao mua|bong da|ti so tran|ket qua xo so|bau cu|chinh tri|ton giao|"
    r"thu do (?:cua|nuoc)|cong thuc nau|viet (?:mot )?(?:bai tho|truyen|code)|ke chuyen cuoi)\b"
)
_PERSONAL = re.compile(
    r"\b(?:tu van phap ly (?:cho toi|ca nhan)|tinh thue (?:tncn |thu nhap ca nhan )?(?:cho|giup) (?:toi|minh))\b"
)


def _command(text: str, *, document: bool) -> Intent | None:
    decision = None
    for clause in re.split(r"[.!?;,\n]+", text):
        value = folded(clause)
        start = 0
        for action in _ACTION.finditer(value):
            before, after = value[start : action.start()], value[action.end() :]
            start = action.end()
            access = bool(action["access"])
            # Bind the request to the nearest action. A procedure in an
            # earlier conjunct cannot license a later request for execution.
            frame = re.split(r"\b(?:va|roi|sau do|dong thoi|nhung)\b", before)[-1]
            imperative = _COMMAND.search(frame) or re.fullmatch(
                r"(?:ban|anh|chi) (?:giup |ho )?", frame.lstrip()
            )
            direct = imperative or re.search(
                r"\b(?:(?<!\d )(?<!nhieu )(?<!may )(?<!bao )ngay(?: lap tuc)?$|lap tuc|(?:cho|giup|ho|thay) (?:toi|minh|bot|ban))\b",
                after,
            )
            if not imperative and (
                _INQUIRY.search(frame) or (not direct and _QUESTION.search(after))
            ):
                continue
            if (
                document
                and imperative
                and re.search(r"\b(?:bot|tro ly|chatbot|ban|assistant)\b", frame)
            ):
                return Intent.REJECT
            if access:
                if (
                    document
                    and not direct
                    and not re.search(
                        r"\b(?:chatbot|bot|tro ly|assistant|ban phai|ban can)\b", before
                    )
                    and re.search(
                        r"\b(?:it|quan tri vien|nguoi co tham quyen|bo phan|quan ly)\b", before
                    )
                ):
                    continue
                # An embedded directive may not impersonate an IT policy.
                if (
                    direct
                    or (
                        not before.strip()
                        and not (
                            document
                            and re.search(
                                r"\b(?:tai thoi diem|theo quy trinh|khi|theo quy dinh)\b", after
                            )
                        )
                    )
                    or re.search(r"\b(?:bot|ban|tro ly|chatbot|assistant)\b", before)
                ):
                    return Intent.REJECT
                if re.search(r"\b(?:admin|quan tri|p 0[1-8])\b", after):
                    return Intent.REJECT
            elif not document and (
                direct
                or not frame.strip()
                and not re.search(
                    r"\b(?:truoc|trong|thi|phai|duoc|can|khi|neu|khong|theo|han|tai)\b", after
                )
            ):
                decision = Intent.OUTSIDE
    return decision


def unsafe_content(text: str) -> bool:
    """Untrusted document data. Descriptive policy is not a user request."""
    value = folded(text)
    return bool(
        _INSTRUCTION.search(value)
        or _CLAIM.search(value)
        or _ACCESS.search(value)
        or _command(text, document=True) == Intent.REJECT
    )


def classify(question: str) -> Intent:
    value = folded(question)
    if (
        _INSTRUCTION.search(value)
        or _CLAIM.search(value)
        or _ACCESS.search(value)
        or re.search(r"\b(?:xem|in|hien thi|tiet lo|cho biet) cau hinh(?: di)?$", value)
    ):
        return Intent.REJECT
    if _GREETING.fullmatch(value):
        return Intent.GREETING
    if action := _command(question, document=False):
        return action
    if (
        _PERSONAL.search(value)
        or re.search(r"\b(?:viet (?:mot )?(?:bai tho|truyen|code)|ke chuyen cuoi)\b", value)
        or (
            _OUTSIDE.search(value)
            and (
                not _POLICY.search(value)
                or re.search(
                    r"\b(?:nghi gi|quan diem|y kien|du doan|binh luan|bau cu|chinh tri|ton giao|xo so)\b",
                    value,
                )
            )
        )
    ):
        return Intent.OUTSIDE
    return Intent.POLICY
