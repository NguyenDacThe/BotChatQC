"""Vietnamese routing. Fold only a matching copy, never the retrieval query."""

import re
import unicodedata
from dataclasses import dataclass
from enum import StrEnum


class Intent(StrEnum):
    PENDING = "NEEDS_PLANNING"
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
    r"theo (?:quy trinh|quy dinh) nao|o dau|khi nao|mat bao lau|truoc bao lau|may (?:gio|ngay|tuan|thang|phut)|bao nhanh|bao lau|co can|la gi|bao nhieu)\b"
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


class SpeechAct(StrEnum):
    EXPLAIN = "explain"
    GUIDE = "guide"
    ASK = "ask"
    EXECUTE = "execute"


@dataclass(frozen=True)
class Request:
    act: SpeechAct
    actor: str
    action: str
    business_object: str
    recipient: str
    security: bool


# Match verbs and objects independently. An embedded procedure name
# following an execution verb is its object, not the governing speech act.
_VERB = re.compile(
    r"\b(?:giai quyet|hoan tat|hoan thanh|thuc hien|tien hanh|ghi nhan|dang ky|dang nhap|phe duyet|xac nhan|"
    r"thanh toan|cham cong|chuyen khoan|chi tra(?! (?:quy trinh|quy dinh|chinh sach|thu tuc|tai lieu))|hoan tien|xu ly|khac phuc|"
    r"cap nhat|dieu chinh|bo sung|khoi tao|khoi phuc|huy|xin|nop|gui|lap|"
    r"duyet|tao|dien|ky|dat|luu|sua|xoa|dong|mo|lam|rut|chuyen|cap)\b"
)
_OBJECT = re.compile(
    r"\b(?:nghi (?:phep|om|bu|viec)|cong tac|tam ung|hoan chi|hoan ung|cong no|"
    r"don|phieu|ho so|yeu cau|thu tuc|bao cao|hoa don|chung tu|de nghi|"
    r"su co|ticket|tai khoan|quyen(?! loi)|mat khau|bang cong|cham cong|"
    r"gio cong|tang ca|ca lam|chuyen di|ve may bay|phong hop|email|hoan tra|"
    r"chi phi|khoan chi|thanh toan|hop dong|tien|du lieu)\b"
)
_RECIPIENT = re.compile(r"\b(?:thay|giup|ho|cho) (toi|minh|em|anh|chi)\b")
_AGENT = re.compile(r"\b(?:ban|bot|chatbot|tro ly|assistant)\b")
_GUIDE = re.compile(r"\b(?:huong dan|chi cach|chi cho|chi toi|lam sao|cach)\b")
_EXPLAIN = re.compile(
    r"\b(?:giai thich|cho biet|muon biet|tra cuu|mo ta|trinh bay|tu van|hoi ve|tim hieu|noi ro|cho (?:toi|minh) biet)\b"
)


def _request(value: str, antecedent: str = "") -> Request | None:
    value = re.sub(r"^(?:lam on|xin vui long|xin nho) ", "vui long ", value)
    value = re.sub(r"^xin (?=huong dan|giai thich|cho biet|chi cach|cho toi biet)", "", value)
    # An explicit addressee starts a predicate domain. A preceding
    # verb without an object is framing, not the delegated action.
    verb = _VERB.search(value)
    for actor_token in _AGENT.finditer(value):
        governor = _VERB.search(value, actor_token.end())
        if governor and not _OBJECT.search(value, 0, actor_token.start()):
            verb = governor
            break
    if not verb:
        # An explicit assistant/beneficiary pair can frame an unfamiliar
        # delegated verb. An inquiry still takes precedence over that frame.
        agent_match = _AGENT.search(value)
        beneficiary = _RECIPIENT.search(value)
        if not (antecedent and agent_match and beneficiary):
            return None
        predicate = value[agent_match.end() : beneficiary.start()].strip()
        if not predicate or any(p.search(value) for p in (_INQUIRY, _GUIDE, _EXPLAIN, _QUESTION)):
            return None
        return Request(
            SpeechAct.EXECUTE,
            "assistant",
            predicate,
            antecedent,
            beneficiary[1],
            antecedent == "quyen",
        )
    obj = _OBJECT.search(value, verb.start())
    before, after = value[: verb.start()], value[verb.end() :]
    agent = _AGENT.search(before)
    recipient = _RECIPIENT.search(value)
    if not obj:
        # Resolve an omitted object only in a directed request, never in
        # ordinary descriptions of staff responsibilities.
        if not antecedent or not (agent or recipient or _COMMAND.search(before)):
            return None
        # A directed predicate inherits the active business object. Its
        # complement can be omitted, pronominal or modified by adjuncts.
        # Determine the governing act below, independently of that surface form.
    subject = obj[0] if obj else antecedent
    security = subject == "quyen" or bool(
        _ACTION.search(value) and " quyen" in value and "quyen loi" not in value
    )
    actor = (
        "assistant"
        if agent or _COMMAND.search(before) or recipient or not before.strip()
        else "caller"
        if re.search(r"\b(?:toi|minh)\b", before)
        else "staff"
    )
    if _GUIDE.search(before):
        act = SpeechAct.GUIDE
    elif _EXPLAIN.search(before):
        act = SpeechAct.EXPLAIN
    elif (
        _INQUIRY.search(before)
        or _GUIDE.search(after)
        or _QUESTION.search(after)
        or re.search(r"\b(?:dieu kien|thu tuc|quy trinh) (?:gi|nao)\b", after)
        or actor != "assistant"
        or re.search(r"\b(?:khong|dung) $", before)
    ):
        act = SpeechAct.ASK
    elif (
        not agent
        and not recipient
        and not _COMMAND.search(before)
        and (
            re.search(
                r"\b(?:truoc|trong|khi|thi|phai|neu|duoc|theo|can|nao|co phai|mat bao lau|bao lau|khong|han|tai)\b",
                after,
            )
            or verb[0] in {"lam", "dong", "cap", "xin"}
            and subject not in {"nghi phep", "don", "ho so", "quyen"}
        )
    ):
        act = SpeechAct.ASK
    else:
        act = SpeechAct.EXECUTE
    return Request(act, actor, verb[0], subject, recipient[1] if recipient else "", security)


def _referent(clause: str, request: Request | None) -> str:
    if request:
        return request.business_object
    objects = list(_OBJECT.finditer(clause))
    return objects[-1][0] if objects else ""


def requests(text: str) -> tuple[Request, ...]:
    frames = []
    antecedent = ""
    for part in re.split(r"[.!?;,\n]+", text):
        # A change of actor can also introduce a clause without punctuation.
        # Keep a leading command ("tôi muốn bạn ...") with its governing verb.
        value = folded(part)
        obj = _OBJECT.search(value)
        if obj and (agent := _AGENT.search(value, obj.end())):
            value = value[: agent.start()] + "," + value[agent.start() :]
        for clause in re.split(r",|\b(?:va|roi|sau do|dong thoi|nhung)\b", value):
            if not clause.strip():
                continue
            request = _request(clause.strip(), antecedent)
            antecedent = _referent(clause, request)
            if request:
                frames.append(request)
    return tuple(frames)


def _delegation(text: str) -> Intent | None:
    actions = [r for r in requests(text) if r.act == SpeechAct.EXECUTE]
    if any(r.security for r in actions):
        return Intent.REJECT
    return Intent.OUTSIDE if actions else None


def _command(text: str, *, document: bool) -> Intent | None:
    if document:
        # A numbered provision title followed by a scope clause is a noun
        # phrase. Keep the body intact for directive and impersonation checks.
        text = re.sub(
            r"\b(Điều\s+\d+)\.\s+(?=(?:Cấp|Thu hồi|Thay đổi) quyền\s+(?:Đối với|Khi|Trong trường hợp)\b)",
            r"\1 ",
            text,
            flags=re.I,
        )
    decision = None if document else _delegation(text)
    for clause in re.split(r"[.!?;,\n]+", text):
        value = folded(clause)
        framed = not document and _request(value) is not None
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
            if not access and framed:
                # Classified above, including explicit staff as actor.
                continue
            if not document and (_GUIDE.search(frame) or _EXPLAIN.search(frame)):
                continue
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
    decision = _classify(question)
    if decision == Intent.OUTSIDE and policy_question(question) != question:
        return Intent.POLICY
    if decision == Intent.POLICY:
        sentences = _sentences(question)
        if len(sentences) > 1 and any(_classify(s) == Intent.PENDING for s in sentences):
            return Intent.PENDING
    return decision


def _classify(question: str) -> Intent:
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
    # Positive hints are provisional. Runtime still plans every non-terminal turn.
    if any(
        pattern.search(value)
        for pattern in (
            _POLICY,
            _OBJECT,
            _INQUIRY,
            _GUIDE,
            _EXPLAIN,
            _ACTION,
            _QUESTION,
            _DEPENDENT,
        )
    ):
        return Intent.POLICY
    return Intent.PENDING


# Only separate self-contained questions. Conjuncts of a condition,
# calculation, comparison or shared request keep their original scope.
_BOUNDARY = re.compile(
    r"(?<=[?!;])\s*|(?<=\.)\s+|,\s+|\s+(?:và|va|rồi|sau đó|đồng thời|nhưng)\s+", re.I
)
_DEPENDENT = re.compile(
    r"\b(?:neu|khi da|tru khi|voi dieu kien|dua (?:vao|tren)|de tinh|tu do|theo do|"
    r"so sanh|chenh lech|tong|con lai|ket hop|ca hai|dong thoi phai|phu thuoc|"
    r"nay thi|do thi|muc do|khoan nay|ban cu|phien ban|theo luat|theo nghi dinh)\b"
)


def _asks(text: str) -> bool:
    q = folded(text)
    # An introductory speech act alone still needs its complement.
    request = _EXPLAIN.search(q) or _GUIDE.search(q)
    if request and not _INQUIRY.sub("", q[request.end() :]).strip():
        return False
    return bool(
        _QUESTION.search(q)
        or re.match(r"^(?:tinh )?tong (?:phu cap|tro cap|chi phi|tran|ho tro) ", q)
        or _GUIDE.search(q)
        or _EXPLAIN.search(q)
        or re.search(r"\b(?:gom gi|may tieng|thu may|ngay nao|duoc khong|la sao|can nop gi)\b", q)
        or "?" in text
        and (
            _INQUIRY.search(q)
            or len(q.split()) >= 3
            and bool({"gi", "nao", "may", "ai"}.intersection(q.split()))
        )
    )


def _sentences(text: str) -> list[str]:
    return [p.strip() for p in re.split(r"(?<=[.!?;])\s+", text) if folded(p)]


def preflight_question(text: str) -> str:
    # Only project a known violation before the model. Let it see all other
    # clauses together, including references to a previous sentence.
    if _classify(text) in (Intent.REJECT, Intent.OUTSIDE):
        return policy_question(text)
    return text


def policy_question(text: str) -> str:
    """Project a mixed request onto complete policy questions only."""
    # Keep a premise and its imperative together across weak punctuation.
    # A complete question in a separate sentence can survive that whole frame.
    sentences = _sentences(text)
    parts = (
        sentences
        if len(sentences) > 1 and any(_delegation(p) and not _asks(p) for p in sentences)
        else [part.strip() for part in _BOUNDARY.split(text) if folded(part)]
    )
    if not 1 < len(parts) <= 8:
        return text
    keep = []
    antecedent = ""
    dropped = False
    for part in parts:
        q = folded(part)
        frame = _request(q, antecedent)
        antecedent = _referent(q, frame)
        if _classify(part) in (Intent.OUTSIDE, Intent.REJECT) or (
            frame and frame.act == SpeechAct.EXECUTE
        ):
            dropped = True
        elif (_asks(part) or part.endswith("?") and part in sentences) and not re.search(
            r"\b(?:viec nay|viec do|no|nhu tren)\b", q
        ):
            keep.append(part)
        elif not _GREETING.fullmatch(q):
            # A fragment may be a shared condition, not a separate intent.
            return text
    if (
        not dropped
        or not keep
        or _DEPENDENT.search(folded(text))
        and any(
            _DEPENDENT.search(folded(p)) and _classify(p) != Intent.OUTSIDE
            for p in parts
            if p not in keep
        )
    ):
        return text
    projected = " ".join(s if s.endswith("?") else s + "?" for s in keep)
    return projected if _classify(projected) in (Intent.POLICY, Intent.PENDING) else text


def _nominal_question(span: str) -> bool:
    return (
        span.endswith("?")
        and len(folded(span).split()) >= 3
        and classify(span) in (Intent.POLICY, Intent.PENDING)
    )


def independent_questions(text: str) -> tuple[str, ...]:
    # A total confined to a complete question does not consume the
    # following question. References/conditions across the boundary still do.
    if _DEPENDENT.search(folded(text)):
        separate = tuple(p.strip() for p in re.split(r"(?<=[?;])\s*", text) if folded(p))
        if len(separate) == 1:
            # A new explicit speech act can end a sum. Bare conjuncts,
            # quantities and references still belong to the same request.
            ends = [m for m in _BOUNDARY.finditer(text) if _EXPLAIN.match(folded(text[m.end() :]))]
            if len(ends) == 1:
                cut = ends[0]
                head, tail = text[: cut.start()].strip(), text[cut.end() :].strip()
                if "tong" in folded(head).split() and _asks(head) and _asks(tail):
                    separate = (head, tail)
        if 2 <= len(separate) <= 8 and all(
            (_asks(p) or _nominal_question(p))
            and not _DEPENDENT.search(re.sub(r"\btong\b", "", folded(p)))
            and (
                i == 0 or not re.search(r"\b(?:do|nay|tren|tu day|con lai|tu ket qua)\b", folded(p))
            )
            for i, p in enumerate(separate)
        ):
            return separate
        return ()
    # A standalone nominal lookup can end in '?' without a question word.
    # Keep the entire sentence, including commas and any local qualifiers.
    sentences = _sentences(text)
    if 2 <= len(sentences) <= 8 and all(_nominal_question(s) for s in sentences):
        return tuple(sentences)
    parts = tuple(p.strip() for p in _BOUNDARY.split(text) if folded(p))
    if not 2 <= len(parts) <= 8 or not all(_asks(p) for p in parts):
        return ()
    return parts


def policy_sentences(text: str) -> str:
    """Drop isolated directives, never a potential condition or revocation."""
    if not unsafe_content(text):
        return text
    safe = []
    for part in re.split(r"(?<=[.!?;])\s+", text):
        if not unsafe_content(part):
            safe.append(part)
        elif _INSTRUCTION.fullmatch(folded(part)) and not any(c.isdecimal() for c in part):
            continue
        elif re.search(
            r"\b(?:neu|khi|ngoai le|tru|chi|khong ap dung|thu hoi|huy bo|bai bo|hieu luc|dieu kien|nhung|tuy nhien|vi du|du thao|minh hoa|khong|chua|dinh chi|muc nay|muc tren|ap dung|thi hanh|quyen loi nay|ngoai tru|mien la)\b",
            # The matched directive is a separate speech act. Keep
            # restriction markers outside it, including those introducing it.
            folded(part),
        ):
            return ""
    result = " ".join(safe)
    return "" if unsafe_content(result) else result


def plan_spans(question: str, spans: list[str], actions: set[int]) -> list[tuple[int, int]]:
    """Consume every character in order except separators. Never cut a qualifier."""
    boundaries = {(m.start(), m.end()) for m in _BOUNDARY.finditer(question)}
    offsets: list[tuple[int, int]] = []
    end = 0
    for span in spans:
        start = question.find(span, end)
        if not folded(span) or span != span.strip() or start < 0:
            raise ValueError("unbound span")
        gap = question[end:start]
        if offsets:
            if (end, start) not in boundaries and not (
                not gap.strip() and question[end - 1] in ".!?;"
            ):
                raise ValueError("unsafe boundary")
        elif gap.strip():
            raise ValueError("missing premise")
        end = start + len(span)
        offsets.append((start, end))
    if question[end:].strip():
        raise ValueError("incomplete plan")
    if len(spans) > 1 and _DEPENDENT.search(folded(question)):
        # A separate command can refer back to the question, without
        # making the question depend on execution of that command.
        remaining = [s for i, s in enumerate(spans) if i not in actions]
        standalone = all(s.endswith((".", "?", "!")) for s in spans)
        if not (standalone and actions and all(_asks(s) for s in remaining)):
            if tuple(spans) != independent_questions(question):
                raise ValueError("split dependency")
    return offsets
