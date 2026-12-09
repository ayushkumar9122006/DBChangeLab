from __future__ import annotations

import re
import secrets

SLUG_PATTERN = r"^[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?$"


def slugify(value: str, max_length: int = 48) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")[:max_length].strip("-")
    return slug or "item"


def slug_with_suffix(base: str) -> str:
    return f"{base[:43]}-{secrets.token_hex(2)}"
