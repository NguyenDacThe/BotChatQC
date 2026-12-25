"""Scoped, per-turn evidence. Public citations and model proposals have no authority here."""

from dataclasses import dataclass
from datetime import date

from minhan.applicability import conditional_clauses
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
        groups = tuple(
            Requirement(part, frozenset(explicit_sources(part.span))) for part in query.parts
        )
        essential = (
            frozenset(choices[i].reference for i, _ in calculation.inputs)
            if calculation
            else frozenset()
        )
        return cls(scope, groups, essential, paired, calculation.operands if calculation else ())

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
        used_sources = {choices[i].evidence.mapping.logical_id for i in claims}
        for i, proofs in claims.items():
            p = choices[i]
            m = p.evidence.mapping
            for claim in proofs:
                # A related-policy note may be quoted only within scope. References
                # governing this predicate additionally need a verified source.
                if not explicit_sources(" ".join((claim.text, *claim.qualifiers))) <= visible:
                    return ()
                governing = (
                    claim.predicate_span,
                    *(part for q in claim.qualifiers for part in conditional_clauses(q)),
                )
                if not explicit_sources(" ".join(governing)) <= used_sources:
                    return ()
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
        for j, indices in links.items():
            if not self.groups[j].sources.issubset(
                choices[i].evidence.mapping.logical_id for i, _ in indices
            ):
                return ()
        return tuple(bound)
