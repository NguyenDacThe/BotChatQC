"""Scoped, per-turn evidence. Public citations and model proposals have no authority here."""

from dataclasses import dataclass
from datetime import date

from minhan.applicability import conditional_clauses
from minhan.calculation import compose
from minhan.chat import explicit_sources
from minhan.domain import AuthorizedScope, Evidence
from minhan.facts import Claim
from minhan.kb import digest
from minhan.quantity import Calculation, Operand
from minhan.semantic import QueryPart, QueryPlan
from minhan.tables import Rate


@dataclass(frozen=True)
class Passage:
    evidence: Evidence
    locator: str
    text: str
    title: str = ""
    cells: str = ""
    rates: tuple[Rate, ...] = ()
    heading: str = ""
    pages: str = ""
    conditions_locator: str = ""

    @property
    def reference(self) -> "EvidenceRef":
        # Neither a request UUID nor a position in the sorted prompt is an evidence key.
        return EvidenceRef(
            self.evidence,
            self.locator,
            self.pages,
            self.conditions_locator,
            digest([self.heading, self.text, self.cells]),
            self.rates,
        )


@dataclass(frozen=True)
class EvidenceRef:
    chunk: Evidence
    locator: str
    pages: str
    conditions_locator: str
    content_key: str
    cells: tuple[Rate, ...]


@dataclass(frozen=True)
class Requirement:
    """A span may contain multiple operands or explicitly named, jointly required sources."""

    part: QueryPart
    sources: frozenset[str]
    required: frozenset[EvidenceRef] = frozenset()
    formula: str = ""

    def complete(self, passages: list[Passage]) -> bool:
        return self.sources.issubset(
            p.evidence.mapping.logical_id for p in passages
        ) and self.required.issubset(p.reference for p in passages)

    def supports(self, proofs: list[tuple[Passage, Claim]], visible: set[str]) -> bool:
        if not proofs or not self.complete([p for p, _ in proofs]):
            return False
        # A related note needs visibility. A reference governing a rule
        # must itself have a proof in this group, never a sibling group.
        used = {p.evidence.mapping.logical_id for p, _ in proofs}
        for p, claim in proofs:
            governing = (
                claim.predicate_span,
                *(part for q in claim.qualifiers for part in conditional_clauses(q)),
            )
            if (
                not self.accepts(p)
                or not explicit_sources(" ".join((claim.text, *claim.qualifiers))) <= visible
                or not explicit_sources(" ".join(governing)) <= used
            ):
                return False
        return True

    def accepts(self, p: Passage) -> bool:
        return not self.sources or p.evidence.mapping.logical_id in self.sources


@dataclass(frozen=True)
class Witness:
    request: Requirement
    ref: EvidenceRef
    reference_date: date
    claim: Claim


@dataclass(frozen=True)
class EvidencePack:
    scope: AuthorizedScope
    groups: tuple[Requirement, ...]
    required: frozenset[EvidenceRef]
    paired: bool
    operands: tuple[Operand, ...]

    @classmethod
    def bind(
        cls,
        query: QueryPlan,
        scope: AuthorizedScope,
        choices: list[Passage],
        calculation: Calculation | None,
        paired: bool,
    ) -> "EvidencePack":
        def bind_part(part: QueryPart) -> Requirement:
            plan = compose(part.span, choices) if query.independent and not paired else calculation
            return Requirement(
                part,
                frozenset(explicit_sources(part.span)),
                frozenset(choices[i].reference for i, _ in plan.inputs) if plan else frozenset(),
                plan.formula if plan else "",
            )

        groups = tuple(bind_part(part) for part in query.parts)
        essential = (
            frozenset(choices[i].reference for i, _ in calculation.inputs)
            if calculation
            else frozenset()
        )
        return cls(scope, groups, essential, paired, calculation.operands if calculation else ())

    def fit(self, choices: list[Passage], budget: int) -> list[Passage]:
        """Keep ranked order, admit joined operands as a unit or skip them."""
        if sum(len(p.text) for p in choices) <= budget:
            return choices
        by_ref = {p.reference: p for p in choices}
        kept: set[EvidenceRef] = set()
        for ref in by_ref:
            if ref in kept:
                continue
            joins = [g.required for g in self.groups if ref in g.required]
            for group in joins or [frozenset({ref})]:
                needed = group - kept
                if not needed.issubset(by_ref):
                    continue
                size = sum(len(by_ref[key].text) for key in needed)
                if size <= budget:
                    kept.update(needed)
                    budget -= size
                    break
        return [p for ref, p in by_ref.items() if ref in kept]

    def covered(self, choices: list[Passage]) -> bool:
        mappings = {p.evidence.mapping for p in choices}
        if not mappings.issubset(self.scope.mappings) or not self.required.issubset(
            p.reference for p in choices
        ):
            return False
        if self.paired and {bool(m.provision_key) for m in mappings} != {True, False}:
            return False
        if len(self.groups) == 1 or self.paired or self.required:
            return all(g.sources.issubset(m.logical_id for m in mappings) for g in self.groups)
        return True

    def bind_claims(
        self,
        choices: list[Passage],
        claims: dict[int, list[Claim]],
        links: dict[int, set[tuple[int, Claim]]],
    ) -> tuple[Witness, ...]:
        if not claims or not self.covered([choices[i] for i in claims]):
            return ()
        bound: list[Witness] = []
        visible = {m.logical_id for m in self.scope.mappings}
        if links:
            for j, pairs in links.items():
                if not 0 <= j < len(self.groups) or any(
                    c not in claims.get(i, []) for i, c in pairs
                ):
                    return ()
                if not self.groups[j].supports([(choices[i], c) for i, c in pairs], visible):
                    return ()
        else:
            proofs = [(choices[i], c) for i, cs in claims.items() for c in cs]
            combined = Requirement(self.groups[0].part, frozenset(), self.required)
            if not combined.supports(proofs, visible):
                return ()
        for i, group_claims in claims.items():
            p = choices[i]
            m = p.evidence.mapping
            for claim in group_claims:
                if (claim.source_id, claim.version, claim.locator) != (
                    m.logical_id,
                    m.version_id,
                    p.locator,
                ):
                    return ()
                owners = [
                    g
                    for j, g in enumerate(self.groups)
                    if g.accepts(p) and (not links or (i, claim) in links.get(j, set()))
                ]
                if not owners:
                    return ()
                bound.extend(Witness(g, p.reference, self.scope.as_of, claim) for g in owners)
        return tuple(bound)
