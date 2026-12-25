"""Bound cardinal operands. Never infer a quantity from a grade or a date."""

import re
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum

from minhan.intent import folded

_NUMBERS = "khong mot hai ba bon nam sau bay tam chin muoi".split()
_ONES = "|".join(_NUMBERS[1:10])
CARDINAL = rf"(?:[1-9][0-9]{{0,5}}|(?:(?:{_ONES}) )?muoi(?: (?:{_ONES}|tu|lam))?|{_ONES})"
_UNITS = {"ngay", "dem", "tuan", "thang", "gio", "phut", "lan", "nam", "nguoi"}
_VALUES = {name: i for i, name in enumerate(_NUMBERS)}
_VALUES.update(tu=4, lam=5)
_NUMBER_WORDS = set(_NUMBERS) | {"tram", "nghin", "ngan", "le", "linh"}


class Operation(StrEnum):
    LOOKUP = "lookup"
    MULTIPLY = "multiply"
    SUM = "sum"


@dataclass(frozen=True)
class Quantity:
    count: int
    unit: str
    span: str

    @property
    def operation(self) -> Operation:
        return Operation.LOOKUP if self.count == 1 else Operation.MULTIPLY


def quantity(span: str) -> Quantity | None:
    """Consume the whole cardinal, never the last digit of a larger number."""
    if not re.fullmatch(r"\w+(?:\s+\w+)+", span):
        return None
    value, _, unit = folded(span).rpartition(" ")
    if unit not in _UNITS or not re.fullmatch(CARDINAL, value):
        return None
    if value.isdecimal():
        return Quantity(int(value), unit, span)
    tens, sep, ones = value.partition("muoi")
    if not sep:
        return Quantity(_VALUES[value], unit, span)
    scale = _VALUES[tens.strip()] if tens else 1
    if tens and scale < 2:
        return None
    return Quantity(10 * scale + _VALUES.get(ones.strip(), 0), unit, span)


def quantities(text: str) -> tuple[Quantity, ...]:
    """Keep original spans. Only a maximal numeral followed by a known unit binds."""
    tokens = list(re.finditer(r"\w+", text))
    words = [folded(m[0]) for m in tokens]
    result = []
    for i, unit in enumerate(words):
        if not i or unit not in _UNITS:
            continue
        j = i - 1
        while j and (words[j - 1] in _NUMBER_WORDS or words[j - 1].isdecimal()):
            if not text[tokens[j - 1].end() : tokens[j].start()].isspace():
                break
            j -= 1
        start = tokens[j].start()
        if re.search(r"(?:[-+−]|\d[.,/])\s*$", text[:start]):
            continue
        if operand := quantity(text[start : tokens[i].end()]):
            result.append(operand)
    return tuple(result)


@dataclass(frozen=True)
class Operand:
    rate: Decimal
    quantity: Quantity
    unit: str
    witness: str
    conditions: tuple[str, ...] = ()
    source: int = 0
    quantity_source: int | None = None

    @property
    def user_supplied(self) -> bool:
        return self.quantity_source is None

    @property
    def product(self) -> Decimal:
        return self.rate * self.quantity.count

    def expression(self, *, compact: bool = False) -> str:
        base = money(self.rate)
        return base if compact and self.quantity.count == 1 else f"{base} × {self.quantity.count}"


def money(amount: Decimal) -> str:
    return f"{amount:,}".replace(",", ".")


@dataclass(frozen=True)
class Calculation:
    operands: tuple[Operand, ...]
    # The index addresses the final, scoped passage list.
    inputs: tuple[tuple[int, str], ...]
    compact: bool = False

    def __post_init__(self) -> None:
        if not self.operands or len({o.unit for o in self.operands}) != 1:
            raise ValueError("Unaligned operands")
        refs = {i for i, _ in self.inputs}
        if any(
            not o.witness
            or o.source not in refs
            or o.quantity.count <= 0
            or (o.quantity_source is not None and o.quantity_source not in refs)
            for o in self.operands
        ):
            raise ValueError("Unbound operand")

    @property
    def operation(self) -> Operation:
        return Operation.SUM if len(self.operands) > 1 else Operation.MULTIPLY

    @property
    def result(self) -> Decimal:
        return sum((o.product for o in self.operands), Decimal(0))

    @property
    def formula(self) -> str:
        terms = " + ".join(o.expression(compact=self.compact) for o in self.operands)
        origin = "bạn cung cấp" if all(o.user_supplied for o in self.operands) else "trong tài liệu"
        counts = ", ".join(o.quantity.span for o in self.operands)
        return f"Theo số lượng {origin} ({counts}), {terms} = {money(self.result)} {self.operands[0].unit}."
