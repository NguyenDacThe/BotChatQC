"""Bound cardinal operands. Never infer a quantity from a grade or a date."""

import re
from dataclasses import dataclass
from enum import StrEnum

from minhan.intent import folded

_NUMBERS = "khong mot hai ba bon nam sau bay tam chin muoi".split()
CARDINAL = r"(?:[1-9][0-9]{0,5}|" + "|".join(_NUMBERS[1:]) + ")"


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
    value, _, unit = folded(span).partition(" ")
    if not unit or not re.fullmatch(CARDINAL, value):
        return None
    return Quantity(int(value) if value.isdecimal() else _NUMBERS.index(value), unit, span)
