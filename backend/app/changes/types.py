"""SQL column types: a canonical spelling and whether a change can lose or reject data."""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import StrEnum

_ALIASES = {
    "character varying": "varchar", "character": "char", "bpchar": "char", "int": "integer",
    "int4": "integer", "int8": "bigint", "int2": "smallint", "bool": "boolean",
    "decimal": "numeric", "float8": "double precision", "double": "double precision",
    "float4": "real", "timestamp with time zone": "timestamptz",
    "timestamp without time zone": "timestamp", "serial": "integer", "bigserial": "bigint",
    "smallserial": "smallint",
}  # fmt: skip
_INTEGERS = {"tinyint": 1, "smallint": 2, "mediumint": 3, "integer": 4, "bigint": 8}


@dataclass(frozen=True)
class SqlType:
    base: str
    args: tuple[int, ...] = ()
    suffix: str = ""  # [], unsigned

    def __str__(self) -> str:
        args = f"({','.join(map(str, self.args))})" if self.args else ""
        return f"{self.base}{args}{self.suffix}"


def parse_type(text: str | None) -> SqlType | None:
    if not text:
        return None
    s = " ".join(text.lower().split()).replace('"', "")
    suffix = ""
    if s.endswith("[]"):
        s, suffix = s[:-2].strip(), "[]"
    if s.endswith(" unsigned"):
        s, suffix = s.removesuffix(" unsigned"), " unsigned" + suffix
    args: tuple[int, ...] = ()
    if match := re.search(r"\(\s*(\d+)\s*(?:,\s*(\d+)\s*)?\)", s):
        args = tuple(int(g) for g in match.groups() if g is not None)
        s = " ".join((s[: match.start()] + " " + s[match.end() :]).split())
    base = _ALIASES.get(s, s)
    if base in _INTEGERS:
        args = () if not (base == "tinyint" and args == (1,)) else args  # display width
    return SqlType(base, args, suffix)


class TypeChange(StrEnum):
    SAME = "same"
    WIDENING = "widening"  # every existing value fits
    NARROWING = "narrowing"  # some existing values may be rejected or altered
    CONVERSION = "conversion"  # a different kind of value


def classify_change(old: SqlType, new: SqlType) -> TypeChange:
    if old == new:
        return TypeChange.SAME
    if old.suffix != new.suffix:
        return TypeChange.CONVERSION
    if old.base in _INTEGERS and new.base in _INTEGERS:
        wider = _INTEGERS[new.base] > _INTEGERS[old.base]
        return TypeChange.WIDENING if wider else TypeChange.NARROWING
    if old.base in ("varchar", "char") and new.base == "text":
        return TypeChange.WIDENING
    if old.base == "text" and new.base == "varchar":
        return TypeChange.NARROWING if new.args else TypeChange.WIDENING
    if old.base == new.base == "varchar" or old.base == new.base == "char":
        if not new.args:
            return TypeChange.WIDENING
        grows = bool(old.args) and new.args[0] >= old.args[0]
        return TypeChange.WIDENING if grows else TypeChange.NARROWING
    if old.base == new.base == "numeric":
        if not new.args:
            return TypeChange.WIDENING
        if not old.args:
            return TypeChange.NARROWING
        (p, s), (np, ns) = (*old.args, 0)[:2], (*new.args, 0)[:2]
        fits = ns >= s and np - ns >= p - s
        return TypeChange.WIDENING if fits else TypeChange.NARROWING
    return TypeChange.CONVERSION


def postgres_keeps_storage(old: SqlType, new: SqlType) -> bool:
    """Whether PostgreSQL can change the type without rewriting the table (binary
    coercible, or a length/precision limit that only grows)."""
    if old == new:
        return True
    if old.suffix or new.suffix:
        return False
    if old.base == "varchar" and new.base in ("varchar", "text"):
        return classify_change(old, new) is TypeChange.WIDENING
    if old.base == "text" and new.base == "varchar":
        return not new.args
    if old.base == new.base == "numeric":
        if not new.args:
            return True
        return bool(old.args) and old.args[1:] == new.args[1:] and new.args[0] >= old.args[0]
    return False
