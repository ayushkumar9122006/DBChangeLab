"""Key-value key patterns, generalised with the same rule as Redis discovery.

A key segment (split on ':') is kept only when it looks like a name (letters, '_' or '-',
up to 32 characters); anything else, including runtime values, becomes '*'. Source-code
patterns and patterns sampled from a live Redis are therefore directly comparable.
"""

from __future__ import annotations

import re

from dbchangelab_analysis.parsing import DYNAMIC

_KEEP_SEGMENT = re.compile(r"^[A-Za-z_-]{1,32}$")


def key_pattern(key: str) -> tuple[str, bool]:
    """Return (pattern, generalised) where generalised means a static segment was replaced."""
    generalised = False
    out = []
    for segment in key.split(":"):
        if DYNAMIC in segment:
            out.append("*")
        elif _KEEP_SEGMENT.match(segment):
            out.append(segment)
        else:
            out.append("*")
            generalised = True
    return ":".join(out), generalised
