"""Conservative checks on complete, server-extracted passages before rendering."""

import re
from typing import TYPE_CHECKING

from minhan.chat import explicit_sources
from minhan.intent import folded
from minhan.tables import TOTAL, render_total

if TYPE_CHECKING:
    from minhan.live import Passage


# Require explicit business concepts and qualifiers in the same passage.
# A title can qualify the topic but never establish a measure on its own.
_CONCEPTS = (
    "nghi phep",
    "nghi le",
    "nghi om",
    "thai san",
    "thu viec",
    "chinh thuc",
    "thoi vu",
    "ban thoi gian",
    "toan thoi gian",
    "thuc tap",
    "cong tac vien",
    "nhan vien",
    "truong phong",
    "giam doc",
    "quan ly",
    "hr",
    "it",
    "finance",
    "cong tac",
    "luu tru",
    "tam ung",
    "hoan ung",
    "hoan chi",
    "quyet toan",
    "phu cap",
    "tro cap",
    "tien thuong",
    "bao hiem",
    "hop dong",
    "ho so",
    "hoa don",
    "chung tu",
    "cham cong",
    "thu hoi",
    "khan cap",
    "mat khau",
    "tai khoan",
    "su co",
    "nghiem trong",
    "ngan sach",
    "dau tu",
    "nghi trua",
    "van phong",
    "lam viec",
    "nghi khong luong",
    "khong ap dung",
    "ngoai tru",
    "tru khi",
    "chi ap dung cho",
    "thuc tap sinh",
    "nguoi phu thuoc",
    "mien bac",
    "mien nam",
    "thu tuc",
    "tham nien",
    "du nam",
    "chua du",
    "khong du",
    "duoi",
    "it nhat",
    "toi da",
    "toi thieu",
    "truoc khi",
    "sau khi",
    "da duyet",
    "chua duyet",
    "khong duoc",
    "khong co",
    "co hoa don",
    "khong luong",
    "huong luong",
    "ngoai le",
    "ngay lam viec",
    "ngay le",
    "nuoc ngoai",
    "trong nuoc",
)
_UNITS = r"ngay|gio|phut|tuan|thang|nam|dem|ky tu|vnd|usd|phan tram"
_CALC = re.compile(
    r"\b(?:tinh tong|tong cong|tong tien|nhan voi|chia cho|cong lai|con lai|chenh lech|quy doi|binh quan|trung binh|tinh giup)\b"
)
_FAKE = re.compile(r"\[\s*(?:tl[\s-]*\d+|nguồn|citation)", re.I)
_RANGE = re.compile(r"\b(\d+) (?:den duoi|toi duoi) (\d+)\b")


def _normalize(text: str) -> str:
    text = re.sub(r"\bnhân sự\b", "HR", text, flags=re.I)
    text = re.sub(r"(?<=\d)\.(?=\d{3}\b)", "", text)
    q = folded(text.replace("%", " phan tram "))
    for a, b in (
        ("nguoi lao dong", "nhan vien"),
        ("nghi benh", "nghi om"),
        ("bao gom", "gom"),
        ("quy trinh", "thu tuc"),
        ("truoc ngay", "truoc khi"),
        ("nghi giua ngay", "nghi trua"),
        ("de nghi", "yeu cau"),
        ("ngay phep", "ngay nghi phep"),
        ("phep nam", "nghi phep nam"),
        ("dong viet nam", "vnd"),
        ("duoc phe duyet", "da duyet"),
        ("da phe duyet", "da duyet"),
        ("truoc luc", "truoc khi"),
    ):
        q = re.sub(r"\b" + a + r"\b", b, q)
    return " " + q + " "


def _range_matches(query: str, body: str) -> bool:
    # An aligned row must contain the requested point, including the lower
    # bound and excluding the upper bound. Header numbers cannot select rows.
    interval = _RANGE.search(body)
    for value in re.findall(r"\b\d+\b", query):
        if interval and (" diem " in query or f" {value} nam " in query):
            if not int(interval[1]) <= int(value) < int(interval[2]):
                return False
        elif f" {value} " not in body:
            return False
    return True


# A heading may establish the subject, but the requested fact must be in the
# sentence itself. Do not join a subject in one sentence to a different claim.
_FACTS = (
    (
        r"ai (?:duoc|co|la|phai)|doi tuong|ap dung cho ai",
        r"nhan vien|can bo|nguoi \w+|quan ly|truong phong|giam doc|thuc tap sinh|cong tac vien|bo phan \w+",
    ),
    (
        r"dieu kien|khi nao duoc",
        r"(?:neu|khi|phai|dieu kien la|du|it nhat|toi thieu|chi ap dung cho) \w+",
    ),
    (
        r"thu tuc|cac buoc|trinh tu",
        r"(?:nop|gui|lap|dien|trinh|dang ky|buoc \d+|phe duyet|tiep nhan) \w+",
    ),
    (
        r"ngoai le|ngoai tru|tru khi",
        r"(?:tru khi|ngoai tru|khong ap dung cho|ngoai le(?: \w+){0,4} (?:la|khi|ap dung|cho)) \w+",
    ),
    (r"luu (?:trong )?bao lau|thoi han luu", r"luu(?: tru)?(?: \w+){0,4} \d+ (?:ngay|thang|nam)"),
)
_COMPONENTS = re.compile(
    r"\b(?:gom|thanh phan|(?:giay to|chung tu) (?:gi|nao)|ho so (?:can|yeu cau) (?:nhung )?gi)\b"
)
_DOCUMENT_ITEM = re.compile(
    r"\b(?:don|giay|phieu|xac nhan|bien ban|bien lai|hoa don|chung tu|ban sao|"
    r"bao cao|hop dong|to khai|bieu mau|de xuat|bang ke|minh chung|quyet dinh|mau \w+)\b"
)


def _fact_present(q: str, sentence: str) -> bool:
    if _COMPONENTS.search(q):
        if re.search(r"\b(?:ho so|giay to|chung tu)\b", q):
            listing = re.search(
                r"\b(?:gom|can co|can nop|kem theo|phai nop|thanh phan|bao ham) (.+)", sentence
            )
            if (
                not listing
                or not _DOCUMENT_ITEM.search(listing[1])
                or re.search(r"\b(?:khong|chua) (?:bao )?(?:gom|can|phai|kem)\b", sentence)
            ):
                return False
        elif not re.search(r"\b(?:gom|bao ham|la|can co) \w+", sentence):
            return False
    for request, fact in _FACTS:
        if re.search(rf"\b(?:{request})\b", q) and not re.search(rf"\b(?:{fact})\b", sentence):
            return False
    if (
        re.search(r"\b(?:tro cap|phu cap|luong|tien thuong|so tien|chi phi)\b", q)
        and re.search(r"\b(?:muc|bao nhieu|may)\b", q)
        and not re.search(r"\b(?:may|bao nhieu) (?:ngay|thang|gio|phan tram)\b", q)
    ):
        if not re.search(r"\b\d+ (?:trieu |nghin )?(?:vnd|dong|usd|phan tram)\b", sentence):
            return False
    for term in ("co hoa don", "du nam", "da duyet", "huong luong"):
        if f" {term} " in q and f" khong {term} " not in q and f" khong {term} " in sentence:
            return False
    return True


def _supports(q: str, p: "Passage") -> bool:
    # The extractor emits one table title, header and aligned row together.
    sentences = (
        [p.text] if " — " in p.text and not p.heading else re.split(r"(?<=[.!?;])\s+", p.text)
    )
    return any(
        _fact_present(q, _normalize(sentence)) and _matches(q, p, sentence)
        for sentence in sentences
        if sentence.strip()
    )


def _matches(q: str, p: "Passage", sentence: str) -> bool:
    body = _normalize(sentence)
    context = _normalize(p.heading + " " + sentence)
    topic = _normalize(p.title)
    if q.startswith(" chi tra "):
        return set(q.split()[2:]) <= set(topic.split()) and bool(
            set(q.split()[2:]) & set(context.split())
        )
    if p.evidence.mapping.provision_key and re.fullmatch(r" (?:noi dung )?dieu khoan (?:nay )?", q):
        return "dieu" in folded(p.locator) and "khoan" in folded(p.locator)
    if " moi thang " in q and not re.search(
        r"\b(?:moi thang|hang thang|thang sau|thang ke tiep)\b", body
    ):
        return False
    # A personnel procedure may identify the population in its title.
    if (
        " nhan vien " in topic
        and " nhan vien " not in context
        and not re.search(r"\b(?:cong tac vien|quan ly|giam doc|thuc tap|thu viec)\b", body)
    ):
        context += "nhan vien "
    if not _range_matches(q, body):
        return False
    for tag in re.findall(r"\b(?:[a-z]\d+|vung [a-z])\b", q):
        if f" {tag} " not in body:
            return False
    for term in _CONCEPTS:
        if f" {term} " in q and f" {term} " not in context:
            return False
    if re.search(r"\b(?:bao nhieu|may) (?:tien|vnd)\b", q) and not re.search(
        r"\b\d+ (?:trieu |nghin )?(?:vnd|dong)\b", body
    ):
        return False
    # A general entitlement must not silently become a special group's rate.
    if re.search(r"\b(?:bao nhieu|may|muc|ty le)\b", q) and re.search(
        r"\b(?:nghi phep|phu cap|tro cap|tien thuong|luong|vnd|usd|ho tro)\b", q
    ):
        roles = r"\b(?:giam doc|truong phong|quan ly|thuc tap sinh|thu viec|cong tac vien|ban thoi gian)\b"
        if set(re.findall(roles, body)) - set(re.findall(roles, q)):
            return False
    if " nghi phep " in q and " nghi phep " not in body:
        return False
    for threshold in re.findall(
        r"\b(?:duoi|tren|tu|it nhat|toi da|toi thieu|sau|truoc|du) \d+ (?:nam|thang|ngay|gio|trieu|vnd)\b",
        q,
    ):
        if threshold not in body and not (_RANGE.search(body) and threshold.startswith("du ")):
            return False
    for condition in re.findall(r"\b(?:neu|khi|voi dieu kien) (.+?) thi\b", q):
        if condition not in context and not (
            _RANGE.search(body) and re.fullmatch(r"(?:da )?du \d+ nam", condition)
        ):
            return False
    for unit in re.findall(rf"\b(?:bao nhieu|may|so) ({_UNITS})\b", q):
        if not re.search(rf"\b\d+ {unit}\b", body) and not (
            " so " + unit + " " in body and _RANGE.search(body)
        ):
            return False
    if any(f" {u} " in q and f" {u} " not in body for u in ("vnd", "usd", "phan tram")):
        return False
    if re.search(r"\b(?:bao lau|bao nhanh|thoi han|han gui)\b", q) and not re.search(
        r"\b(?:\d+ (?:ngay|gio|phut|tuan|thang|nam)|ngay lam viec thu \d+|ngay lap tuc)\b", body
    ):
        return False
    if " ty le " in q and " phan tram " not in body:
        return False
    if " nghi phep " in q and re.search(r"\b(?:bao nhieu|may) ngay\b", q):
        if not _RANGE.search(body):
            if re.search(r"\b(?:khong duoc|khong ap dung|khong co quyen) nghi phep\b", body):
                return False
            if not re.search(
                r"\b(?:nghi phep(?: nam)?(?: la| duoc| toi da)? \d+ ngay|\d+ ngay nghi phep)\b",
                body,
            ):
                return False
            if re.search(r"\b(?:nop don|bao truoc|truoc \d+ ngay|thoi han nop)\b", body):
                return False
    # Require content-bearing words beyond the requested measure. Unknown
    # subjects cannot be explained by a matching number alone.
    core = re.sub(
        r"\b(?:xin chao|cho biet|theo|tai minh an|minh an|cong ty|noi bo|quy dinh|quy che|chinh sach|ban cu|phien ban|hien hanh|toi|nguoi|duoc|la|thi|can|phai|cho|tai|khi|neu|co|gi|nao|the nao|may|bao nhieu|bao lau|bao nhanh|theo bang|trong|va|voi|the|sao|nay|cua|o|tu|theo luat|luat|da|bieu|nhung|bao gio)\b",
        " ",
        q,
    )
    terms = {s for s in core.split() if not s.isdigit()}
    if not terms:
        return False
    # Exclude the deadline and submission verb from the subject comparison.
    if " thoi han " in q and terms.intersection({"nop", "gui"}):
        if not re.search(r"\b(?:nop|gui)\b", body):
            return False
        terms -= {"nop", "gui", "thoi", "han", "thong", "thuong"}
        if not terms:
            return False
    common = terms & set(context.split())
    if len(common) >= 2:
        common.update(terms & set(topic.split()))
    return len(common) >= min(2, len(terms)) and 2 * len(common) >= len(terms)


def verified_selection(
    question: str,
    choices: list["Passage"],
    indices: list[int],
    direct: bool,
    *,
    reviewed: frozenset["Passage"] = frozenset(),
) -> bool:
    if (
        not indices
        or len(indices) > 3
        or len(set(indices)) != len(indices)
        or any(type(i) is not int or not 0 <= i < len(choices) for i in indices)
    ):
        return False
    chosen = [choices[i] for i in indices]
    if any(
        not p.evidence.mapping.active
        or p.evidence.mapping.bucket == "G-LOCK"
        or (p.evidence.mapping.provision_key is not None and p not in reviewed)
        or not p.locator.strip()
        or not p.text.strip()
        or _FAKE.search(p.text + " " + p.locator)
        or (re.match(r"^Điều \d+\.", p.heading) and p.heading.split(".")[0] != p.locator)
        for p in chosen
    ):
        return False
    if direct:
        if len(chosen) != 1:
            return False
        row = chosen[0]
        if total := TOTAL.fullmatch(question):
            result = render_total(row.rates, total[1].upper(), total[2].upper())
            if not result:
                return False
            rendered, band = result
        else:
            cells = [r for r in row.rates if r.single_lookup(question)]
            if len(cells) != 1 or cells[0].unit != "VND/người":
                return False
            rendered, band = cells[0].render(), cells[0].band
        return row.text.startswith(rendered + " ") and row.locator.endswith(", " + band)
    # Commencement is verified separately against the pinned provision.
    if (
        len(chosen) == 1
        and chosen[0].evidence.mapping.provision_key
        and "hiệu lực" in chosen[0].text.casefold()
    ):
        return True
    if _CALC.search(folded(question)) or re.search(r"\d\s*[+*/×-]\s*\d", question):
        return False
    parts = []
    for clause in re.split(r"\s+v[àa]\s+|[,;?]+", question, flags=re.I):
        q = _normalize(re.sub(r"\btl[\s–-]*\d+\b", " ", clause, flags=re.I))
        if q.strip() not in {
            "",
            "xin chao",
            "chao ban",
            "theo",
            "theo ban cu",
            "theo phien ban cu",
        }:
            parts.append((q, explicit_sources(clause)))
    if not parts or len(parts) > 8:
        return False
    # A bare historical request can only identify a unique archived source.
    if len(parts) == 1 and re.fullmatch(r" (?:phien )?ban cu (?:thi sao |the nao )?", parts[0][0]):
        return len({p.evidence.mapping for p in choices}) == 1 and len(chosen) == 1
    used = set()
    for q, refs in parts:
        matches = []
        for i, p in enumerate(choices):
            if refs and p.evidence.mapping.logical_id not in refs:
                continue
            if p.rates:
                ok = any(r.matches(question) for r in p.rates) and any(
                    x in q for x in (" luu tru ", " cong tac ", " phu cap an ")
                )
            elif p.evidence.mapping.provision_key and "hiệu lực" in p.text.casefold():
                ok = " hieu luc " in q
            else:
                ok = _supports(q, p)
            if ok:
                matches.append(i)
        covered = set(indices).intersection(matches)
        if not covered:
            return False
        used.update(covered)
        # Reject conflicting quantities even if the selector hid one option.
        for unit in re.findall(rf"\b(?:bao nhieu|may|so) ({_UNITS})\b", q):
            values = {
                v
                for i in matches
                for v in re.findall(rf"\b(\d+) {unit}\b", _normalize(choices[i].text))
            }
            if len(values) > 1:
                return False
    return used == set(indices)
