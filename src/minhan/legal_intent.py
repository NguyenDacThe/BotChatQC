"""Narrow evidence checks for commencement provisions in the week-one release."""

import re

from minhan.kb import clean
from minhan.release import Provision


def supports_question(review: Provision, question: str) -> bool:
    """An effective date does not establish present applicability or benefits.

    Match a date question about the cited act, not just an overlapping keyword.
    The input comes from the pinned review, never from a model-written citation.
    """
    text = clean(review.excerpt).casefold()
    if "hiệu lực" not in text:
        return True  # Other reviewed provisions have no commencement restriction.
    label, _, body = text.partition(" — ")
    act = re.fullmatch(r"(.+) \(([^()]+)\)", label)
    if not act or not re.search(r"có hiệu lực (?:thi hành )?(?:kể )?từ ngày ", body):
        return False
    title, number = act.groups()
    title = title.removesuffix(" (văn bản hợp nhất)")
    q = clean(question).casefold().rstrip(" ?.").strip()
    article = review.article.split(",")[0].casefold()
    q = re.sub(rf"\b(?:theo )?{re.escape(article)}\b,?", "", q)
    q = clean(q).removeprefix("theo ")
    # Require the exact act name or the exact identifier and compatible type.
    # Any extra number, conflicting name or additional request remains unmatched.
    if q.startswith(title + " "):
        q = q.removeprefix(title + " ")
        q = re.sub(rf"^(?:số )?{re.escape(number)} ", "", q)
    else:
        kind = (
            "nghị định" if number.endswith("/nđ-cp") else "thông tư" if "/tt-" in number else "luật"
        )
        found = re.match(rf"{kind} (?:số )?{re.escape(number)} ", q)
        if not found:
            return False
        q = q[found.end() :]
        if q.startswith("về "):
            detail = q.partition(" bắt đầu ")[0].partition(" có hiệu lực")[0]
            if detail.removeprefix("về ") not in title:
                return False
            q = q.removeprefix(detail).strip()
    q = q.removeprefix("ghi ").removeprefix("quy định ")
    if re.fullmatch(
        r"(?:ngày |thời điểm )?(?:bắt đầu )?(?:có )?hiệu lực(?: thi hành)? "
        r"(?:(?:kể )?từ |là )?(?:ngày nào|bao giờ|khi nào|thời điểm nào)",
        q,
    ):
        return True
    # A fiscal-period exception is answerable only if the same clause expressly
    # covers that income type and residency. Never infer a tax rate.
    period = re.fullmatch(
        r"ngày hiệu lực và kỳ áp dụng với (tiền lương|tiền công|thu nhập từ kinh doanh) của cá nhân cư trú (?:thế nào|là khi nào)",
        q,
    )
    return bool(
        period and period[1] in body and "của cá nhân cư trú áp dụng từ kỳ tính thuế" in body
    )


def internal_subject(question: str, evidence: str) -> bool:
    """A second citation must match the policy subject, not just its category."""
    q = re.sub(
        r"\b(?:tại minh an|minh an|công ty|nội bộ|quy định|chính sách|bao lâu|bao nhiêu|khi nào|thế nào|ở đâu|thời hạn)\b",
        " ",
        question.casefold(),
    )
    q = re.sub(r"\b(?:đề nghị|yêu cầu|thì|phải|trong|cần|được|là|tại|gì|nào|về)\b", " ", q)
    words = re.findall(r"\w+", q)
    tokens = re.findall(r"\w+", evidence.casefold())
    return (
        len(words) >= 2
        and set(words) <= set(tokens)
        and bool(
            set(zip(words, words[1:], strict=False)) & set(zip(tokens, tokens[1:], strict=False))
        )
    )
