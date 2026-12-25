"""Conservative checks on complete, server-extracted passages before rendering."""

import re
from dataclasses import replace
from datetime import date
from itertools import combinations
from typing import TYPE_CHECKING

from minhan.applicability import (
    EffectiveInterval,
    Rule,
    Status,
    has_condition,
    requested_status,
    rules,
    status,
)
from minhan.calculation import compose
from minhan.chat import explicit_sources
from minhan.facts import Claim, Kind, clauses, extract, fact, pending
from minhan.facts import normalize as _normalize
from minhan.intent import folded, unsafe_content
from minhan.quantity import Operation
from minhan.tables import (
    daily_amount,
    rate_answer,
    render_total,
    row_applies,
    seniority_band,
    simple_heading,
    sum_request,
)
from minhan.temporal import Schedule, deadline, period_modifier, prove_schedule, schedule

if TYPE_CHECKING:
    from minhan.domain import AuthorizedScope
    from minhan.evidence import EvidencePack, Passage
    from minhan.semantic import RequestedMeasure, SemanticQuery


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


def _range_matches(query: str, body: str) -> bool:
    # An aligned row must contain the requested point, including the lower
    # bound and excluding the upper bound. Header numbers cannot select rows.
    interval = _RANGE.search(body)
    band = seniority_band(body)
    for value in re.findall(r"\b\d+\b", query):
        if band and f" {value} nam " in query:
            if len(value) > 3 or not band.contains(int(value)):
                return False
        elif interval and (" diem " in query or f" {value} nam " in query):
            if not int(interval[1]) <= int(value) < int(interval[2]):
                return False
        elif f" {value} " not in body:
            return False
    return True


# A matching clause is a witness, not a publication boundary. Keep the
# original, bounded article (including its heading) unless a trailing
# independent charge can be separated without cutting a qualification.
_CHARGE = re.compile(r"(?:chi phi|le phi|phi xu ly) (?:la )?\d+ (?:vnd|dong)")


def _claim(p: "Passage", text: str, q: str = "") -> Claim | None:
    m = p.evidence.mapping
    body = _normalize(text)
    table = " — " in text or text.count(" | ") >= 2
    bound = extract(q, body, table) if q else fact(body, Kind.POLICY, "", "")
    if not bound or q and not _matches(q, p, text):
        return None
    heading = p.heading.strip()
    unit = p.text
    if not m.provision_key and pending(_normalize(heading + " " + unit)):
        return None
    if q and not table and not m.provision_key:
        before, hit, after = unit.partition(text)
        if not hit:
            return None
        if not before and _CHARGE.fullmatch(folded(after)):
            after = ""
        if bound.kind == Kind.RATE and " tam ung " in q and " tam ung " not in _normalize(unit):
            return None
        if bound.kind in {
            Kind.LEAVE,
            Kind.RATE,
            Kind.PROCESSING,
            Kind.RESPONSE,
            Kind.BENEFIT,
            Kind.LIMIT,
            Kind.FEE,
        }:
            # Scope outside the witness may restrict, never extend, a grant.
            scope = _normalize(heading + " " + before + " " + after)
            for role in (
                "thu viec",
                "cong tac vien",
                "quan ly",
                "giam doc",
                "thuc tap sinh",
                "truong phong",
            ):
                if (
                    f" {role} " in scope
                    and f" {role} " not in q
                    and not re.search(r"\b(?:tru|ngoai le|khong ap dung|rieng)\b", scope)
                ):
                    return None
            if (
                (
                    not re.search(r"\b(?:ngoai le|ngoai tru|rieng)\b", scope)
                    and re.search(
                        r"\b(?:khong|chua) (?:duoc huong|duoc nghi|ap dung|co hieu luc)\b",
                        _normalize(before),
                    )
                )
                or re.search(
                    r"\b(?:khong ap dung cho|ngoai tru|tru) nhan vien\b", _normalize(after)
                )
                and " nhan vien " in q
            ):
                return None
        rendered = before + text + after
        if bound.kind in {
            Kind.LEAVE,
            Kind.PROCESSING,
            Kind.RESPONSE,
            Kind.BENEFIT,
            Kind.LIMIT,
            Kind.FEE,
        }:
            # Abstain when the surrounding unit mixes unrelated assertions
            # with this rule and their attachment cannot be proven.
            for part in (before, after):
                if folded(part) and not re.search(
                    r"\b(?:chi|can|phai|khong|chua|ap dung|duoc|dieu kien|doi tuong|danh cho|doi voi|neu|khi|co|du|tru|ngoai|rieng|tuy nhien|truong hop|nghi|bao truoc|gioi han|yeu cau|xu ly|phan hoi)\b",
                    folded(part),
                ):
                    return None
    else:
        rendered = text
        before = after = ""
    if re.fullmatch(r"(?:dieu \d+ )?(?:noi dung|muc|khac)?", folded(heading)):
        heading = ""
    if heading and not m.provision_key and not rendered.startswith(heading):
        rendered = rendered + " " + heading if p.rates else heading + " " + rendered
    inline = re.search(
        r"\b(?:nếu|khi|với điều kiện|miễn là|ngoại lệ|trừ khi|không áp dụng|chỉ áp dụng|phải có)\b.+",
        text,
        re.I,
    )
    qualifiers = tuple(
        v.strip() for v in (heading, before, inline[0] if inline else "", after) if v.strip()
    )
    return Claim(
        m.logical_id,
        m.version_id,
        p.locator,
        rendered,
        bound,
        unit,
        text,
        qualifiers,
        effective=EffectiveInterval.parse(heading).intersect(EffectiveInterval.parse(unit)),
    )


def _claims(
    q: str, p: "Passage", hint: Schedule | None = None, day: date | None = None
) -> list[Claim]:
    # Reviewed law is immutable and independently checked by the release gate.
    m = p.evidence.mapping
    if m.provision_key:
        if re.fullmatch(r" (?:noi dung )?dieu khoan (?:nay )?", q):
            c = _claim(p, p.text)
            return [c] if c and _matches(q, p, p.text) else []
        c = _claim(p, p.text, q)
        return [c] if c else []
    if not row_applies(q, p.text):
        return []
    wanted = requested_status(q)
    accepted = []
    request = schedule(q, hint)
    if hint and (
        not request
        or request.action != hint.action
        or request.kind != hint.kind
        or request.period != hint.period
        or request.unit
        and request.unit != hint.unit
    ):
        return []
    for ordinal, rule in enumerate(rules(p.heading, p.text)):
        if rule.status != wanted and not (
            wanted == Status.HISTORICAL and rule.status == Status.CURRENT and " ban cu " in q
        ):
            continue
        unit = replace(p, text=rule.text)
        candidates = []
        proof = (
            prove_schedule(request, q, rule.text, p.heading) if request else deadline(q, rule.text)
        )
        if request or proof:
            if (
                proof
                and (not hint or not hint.unit or proof.unit == hint.unit)
                and not pending(_normalize(rule.text))
            ):
                full = " ".join(filter(None, (p.heading, rule.text)))
                if request and request.operand and request.operation == Operation.MULTIPLY:
                    unit_label = {"gio": "giờ", "phut": "phút", "lan": "lần"}[proof.unit]
                    period_label = {"ngay": "ngày", "tuan": "tuần", "thang": "tháng"}[proof.period]
                    count = request.operand.count
                    full += (
                        f" Theo số lượng bạn cung cấp ({count} {period_label}), "
                        f"{proof.value} × {count} = {int(proof.value) * count} {unit_label}."
                    )
                candidates.append(
                    Claim(
                        m.logical_id,
                        m.version_id,
                        p.locator,
                        full,
                        proof,
                        p.text,
                        rule.text,
                        (rule.text,),
                    )
                )
        else:
            candidates.extend(c for span in clauses(rule.text) if (c := _claim(unit, span, q)))
        for c in candidates:
            grant = c.evidence.kind in (Kind.LEAVE, Kind.BENEFIT, Kind.FEE, Kind.LIMIT)
            if p.heading and not Rule(p.heading, rule.status).supports(
                p.heading, grant=grant, day=day
            ):
                continue
            if not rule.supports(c.predicate_span, grant=grant, day=day):
                continue
            interval = EffectiveInterval.parse(p.heading).intersect(rule.effective)
            if rule.status == Status.CURRENT and not interval.covers(day):
                continue
            conditional = interval != EffectiveInterval() or has_condition(c.text)
            accepted.append(
                replace(
                    c,
                    rule=ordinal,
                    effective=interval,
                    source_unit=p.text,
                    evidence=replace(c.evidence, status=rule.status, conditional=conditional),
                )
            )
    return accepted


def _supports(q: str, p: "Passage") -> bool:
    return bool(_claims(q, p))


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
    has_range = bool(_RANGE.search(body) or seniority_band(body))
    for threshold in re.findall(
        r"\b(?:duoi|tren|tu|it nhat|toi da|toi thieu|sau|truoc|du) \d+ (?:nam|thang|ngay|gio|trieu|vnd)\b",
        q,
    ):
        if threshold not in body and not (has_range and threshold.startswith("du ")):
            return False
    for condition in re.findall(r"\b(?:neu|khi|voi dieu kien) (.+?) thi\b", q):
        if has_range:
            condition = re.sub(r"^(?:da )?du \d+ nam\b", "", condition).strip()
        if condition and condition not in context:
            return False
    for unit in re.findall(rf"\b(?:bao nhieu|may|so) ({_UNITS})\b", q):
        if not re.search(rf"\b\d+ {unit}\b", body) and not (
            " so " + unit + " " in body and has_range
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
    # Require content-bearing words beyond the requested measure. Unknown
    # subjects cannot be explained by a matching number alone.
    core = re.sub(
        r"\b(?:xin chao|cho biet|theo|tai minh an|minh an|cong ty|noi bo|quy dinh|quy che|chinh sach|ban cu|phien ban|hien hanh|toi|caller|nguoi|duoc|la|thi|can|phai|cho|tai|khi|neu|co|gi|nao|the nao|may|bao nhieu|bao lau|bao nhanh|theo bang|trong|va|voi|the|sao|nay|cua|o|tu|theo luat|luat|da|bieu|nhung|bao gio)\b",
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


def operational(p: "Passage", scope: "AuthorizedScope | None") -> bool:
    for span in (p.heading, p.text):
        if not span:
            continue
        rule = Rule(span, status(folded(span)))
        if rule.status != Status.CURRENT or not rule.supports(
            span, grant=False, day=scope.as_of if scope else None
        ):
            return False
    return True


def verified_claims(
    question: str,
    choices: list["Passage"],
    indices: list[int],
    direct: bool,
    *,
    reviewed: frozenset["Passage"] = frozenset(),
    scope: "AuthorizedScope | None" = None,
    requests: tuple["RequestedMeasure", ...] = (),
) -> dict[int, list[Claim]]:
    if (
        not indices
        or len(indices) > 3
        or len(set(indices)) != len(indices)
        or any(type(i) is not int or not 0 <= i < len(choices) for i in indices)
    ):
        return {}
    chosen = [choices[i] for i in indices]
    requested_ids = explicit_sources(question)
    if requested_ids and requested_ids != {p.evidence.mapping.logical_id for p in chosen}:
        return {}
    # The authorized snapshot enforces one immutable version per logical ID.
    if scope is not None and any(p.evidence.mapping not in scope.mappings for p in chosen):
        return {}
    if any(
        not p.evidence.mapping.active
        or not p.evidence.mapping.version_id.int
        or unsafe_content(" ".join((p.heading, p.text, p.title, p.locator, p.cells)))
        or p.evidence.mapping.bucket == "G-LOCK"
        or (p.evidence.mapping.provision_key is not None and p not in reviewed)
        or not p.locator.strip()
        or not p.text.strip()
        or _FAKE.search(" ".join((p.text, p.heading, p.locator)))
        or (re.match(r"^Điều \d+\.", p.heading) and p.heading.split(".")[0] != p.locator)
        for p in chosen
    ):
        return {}

    def single(text: str) -> dict[int, list[Claim]]:
        if not chosen[0].evidence.mapping.provision_key and not operational(chosen[0], scope):
            return {}
        claim = _claim(chosen[0], text)
        return {indices[0]: [claim]} if claim else {}

    if direct:
        if len(chosen) != 1:
            plan = compose(question, choices)
            if not plan or {i for i, _ in plan.inputs} != set(indices):
                return {}
            proofs: dict[int, list[Claim]] = {}
            for i, display in plan.inputs:
                p = choices[i]
                if p.evidence.mapping.provision_key or not operational(p, scope):
                    return {}
                witness = _claim(p, p.text)
                if not witness:
                    return {}
                proofs.setdefault(i, []).append(
                    replace(witness, text=" ".join(filter(None, (display, p.heading))))
                )
            return proofs
        row = chosen[0]
        if total := sum_request(question):
            result = render_total(row.rates, total)
            if not result:
                return {}
            rendered, band = result
        else:
            cells = [r for r in row.rates if rate_answer(r, question)]
            if len(cells) != 1 or cells[0].unit != "VND/người":
                return {}
            rendered, band = rate_answer(cells[0], question) or "", cells[0].band
        return (
            single(rendered)
            if row.text.startswith(rendered + " ") and row.locator.endswith(", " + band)
            else {}
        )
    # Commencement is verified separately against the pinned provision.
    if (
        len(chosen) == 1
        and chosen[0].evidence.mapping.provision_key
        and "hiệu lực" in chosen[0].text.casefold()
    ):
        return single(chosen[0].text)
    if len(chosen) == 1 and not requests and not chosen[0].rates:
        row = chosen[0]
        amount = daily_amount(question, row.text)
        if amount:
            if (
                row.evidence.mapping.provision_key
                or not operational(row, scope)
                or not simple_heading(row.heading)
                or status(folded(row.text)) != Status.CURRENT
            ):
                return {}
            if any(daily_amount(question, p.text) not in (None, amount) for p in choices):
                return {}
            bound = replace(
                fact(folded(row.text), Kind.BENEFIT, amount.operand, "vnd"), period=amount.period
            )
            m = row.evidence.mapping
            return {
                indices[0]: [
                    Claim(
                        m.logical_id,
                        m.version_id,
                        row.locator,
                        row.text + " " + amount.formula,
                        bound,
                        row.text,
                        row.text,
                        (),
                    )
                ]
            }
    # A total can be a documented measure. It is never permission to
    # derive a missing denominator or to perform arbitrary arithmetic.
    if (
        _CALC.search(folded(question))
        and not (
            re.search(r"\b(?:tong cong|tinh tong)\b", folded(question))
            and schedule(_normalize(question))
        )
    ) or re.search(r"\d\s*[+*/×-]\s*\d", question):
        return {}
    if re.search(r"(?:[-+−]\s*\d|\d[.,/]\d)", question) and schedule(_normalize(question)):
        return {}
    parts = []
    # An example/history marker governs the following clause across a comma.
    question = re.sub(
        r"\b((?:theo |trong )?(?:ví dụ|vi du|minh họa|quy định cũ|trước đây))\s*,\s*",
        r"\1 ",
        question,
        flags=re.I,
    )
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
        return {}
    # A bare historical request can only identify a unique archived source.
    if len(parts) == 1 and re.fullmatch(r" (?:phien )?ban cu (?:thi sao |the nao )?", parts[0][0]):
        if len({p.evidence.mapping for p in choices}) == 1 and len(chosen) == 1:
            return single(chosen[0].text)
        return {}
    # Keep antecedents of a compound condition with the question they
    # constrain. A separate selected source cannot satisfy the condition.
    joined: list[tuple[str, set[str]]] = []
    for q, refs in reversed(parts):
        if (
            joined
            and (period_modifier(q) or re.match(r" (?:lam du|neu) ", q))
            and not re.search(r"\b(?:thi|bao nhieu|may|bao lau|nao|gi)\b", q)
        ):
            tail, ids = joined.pop()
            q, refs = q + tail.lstrip(), refs | ids
        joined.append((q, refs))
    parts = list(reversed(joined))
    # A source restriction must hold for each selected passage. It cannot
    # prove a row, supply a value or cover another part of the question.
    restrictions = [q for q, _ in parts if q.startswith(" chi tra ")]
    if any(not _matches(q, p, p.text) for q in restrictions for p in chosen):
        return {}
    parts = [(q, refs) for q, refs in parts if q not in restrictions]
    if not parts:
        return {}
    used: dict[int, list[Claim]] = {}
    remaining = list(requests)
    for q, refs in parts:
        hint = None
        if remaining:
            candidate = remaining[0].anchored(q)
            if candidate:
                hint = candidate
                remaining.pop(0)
        values = set()
        covered = False
        for i, p in enumerate(choices):
            if refs and p.evidence.mapping.logical_id not in refs:
                continue
            if p.rates:
                if not operational(p, scope):
                    continue
                rates = [r for r in p.rates if r.matches(question) and r.unit == "VND/người"]
                if len(rates) != 1 or not any(
                    x in q for x in (" luu tru ", " cong tac ", " phu cap an ")
                ):
                    continue
                rendered = rates[0].render()
                if not p.text.startswith(rendered + " ") or not p.locator.endswith(
                    ", " + rates[0].band
                ):
                    continue
                candidates = [_claim(p, rendered)]
            elif p.evidence.mapping.provision_key and "hiệu lực" in p.text.casefold():
                candidates = [_claim(p, p.text)] if p in reviewed and " hieu luc " in q else []
            else:
                candidates = list(_claims(q, p, hint, scope.as_of if scope else None))
            for c in candidates:
                if not c:
                    continue
                if c.evidence.unit:
                    values.add(
                        (
                            c.evidence.value,
                            c.evidence.unit,
                            c.evidence.period,
                            c.evidence.comparator,
                        )
                    )
                if i in indices:
                    covered = True
                    group = used.setdefault(i, [])
                    if c not in group:
                        group.append(c)
        if not covered or len(values) > 1:
            return {}
    return used if not remaining and set(used) == set(indices) else {}


def independent_claims(
    pack: "EvidencePack",
    choices: list["Passage"],
    proposal: "SemanticQuery",
    reviewed: frozenset["Passage"],
    links: dict[int, set[tuple[int, Claim]]],
    aligned: list["Passage"],
) -> tuple[dict[int, list[Claim]], int]:
    """Verify each complete request against the full conflict set.

    The selector can name at most three refs. Check their nonempty subsets
    jointly (at most seven), never combine isolated successes for a join.
    Deterministic arithmetic uses the original pinned inputs, independent
    of which passages the selector picked for prose.
    """
    groups = pack.groups
    if (
        tuple(proposal.parts) != tuple(g.part.span for g in groups)
        or proposal.ambiguous
        or len(proposal.indices) > 3
        or any(i >= len(choices) for i in proposal.indices)
    ):
        return {}, len(groups)
    context = choices + [p for p in aligned if p not in choices]
    result: dict[int, list[Claim]] = {}
    hints = list(proposal.requests)
    visible = {m.logical_id for m in pack.scope.mappings}
    for j, group in enumerate(groups):
        question = group.part.span
        hint: tuple[RequestedMeasure, ...] = ()
        if hints and hints[0].anchored(_normalize(question)):
            hint = (hints.pop(0),)
        candidates = [i for i in proposal.indices if group.accepts(choices[i])]
        if group.required:
            selected = [i for i, p in enumerate(choices) if p.reference in group.required]
            if not group.complete([choices[i] for i in selected]):
                continue
            # Derived rows for sibling lookups may project the same
            # physical cells. Rebind only the exact, pre-pruning join.
            inputs = [choices[i] for i in selected]
            plan = compose(question, inputs)
            if not plan or plan.formula != group.formula or not group.part.binds(plan):
                continue
            local_proof = verified_claims(
                question,
                inputs,
                list(range(len(inputs))),
                True,
                reviewed=reviewed,
                scope=pack.scope,
            )
            batches = [selected]
        else:
            batches = [
                list(batch)
                for size in range(1, len(candidates) + 1)
                for batch in combinations(candidates, size)
            ]
        for batch in batches:
            direct = bool(group.required or len(batch) == 1 and choices[batch[0]].rates)
            proof = (
                {selected[i]: cs for i, cs in local_proof.items()}
                if group.required
                else verified_claims(
                    question,
                    context,
                    batch,
                    direct,
                    reviewed=reviewed,
                    scope=pack.scope,
                    requests=hint,
                )
            )
            pairs = [(i, c) for i, cs in proof.items() for c in cs]
            if not group.supports([(choices[i], c) for i, c in pairs], visible):
                continue
            if not group.required and any(
                sum(x.ref == i and x.agrees(c) for x in proposal.claims) != 1 for i, c in pairs
            ):
                continue
            links[j] = set(pairs)
            for i, c in pairs:
                if c not in result.setdefault(i, []):
                    result[i].append(c)
            break
    return ({}, len(groups)) if hints else (result, len(groups) - len(links))


def verified_selection(
    question: str,
    choices: list["Passage"],
    indices: list[int],
    direct: bool,
    *,
    reviewed: frozenset["Passage"] = frozenset(),
) -> bool:
    return bool(verified_claims(question, choices, indices, direct, reviewed=reviewed))
