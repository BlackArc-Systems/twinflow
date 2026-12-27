"""How ids are put in order: as text, or with their digits read as numbers.

As text `WO-10` is before `WO-9`; as a number `WO-9` comes first. Solvers read
it for the last tie, and other packages use `id_key` to list or rank orders the same way.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Literal

IdOrder = Literal["text", "number"]
ID_ORDERS: tuple[IdOrder, ...] = ("text", "number")

_PIECES = re.compile(r"[0-9]+|[^0-9]")
_DIGIT = ord("0")

IdKey = tuple[tuple[tuple[int, int, str], ...], str]


def id_key(value: str, order: IdOrder) -> IdKey:
    """Sort key of an id. `number` reads each run of the digits 0 to 9 as one number.

    Every other character sorts as it does in text. Ids equal as numbers (9 and 09) go by text.
    """
    if order == "text":
        return (), value
    return tuple(map(_piece_key, _PIECES.findall(value))), value


def _piece_key(piece: str) -> tuple[int, int, str]:
    """A digit run by its length, then its digits: number order at any length, without `int`."""
    if "0" <= piece[0] <= "9":
        digits = piece.lstrip("0")
        return _DIGIT, len(digits), digits
    return ord(piece), 0, ""


def id_order_param(params: Mapping[str, object]) -> IdOrder:
    """The `id_order` method param (default `text`); ValueError for an unknown value."""
    value = params.get("id_order", "text")
    for known in ID_ORDERS:
        if value == known:
            return known
    raise ValueError(f"id_order must be one of {', '.join(ID_ORDERS)}")
