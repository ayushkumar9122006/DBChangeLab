"""Redaction of secrets in adapter error messages."""

from __future__ import annotations

import re
from collections.abc import Iterable

REDACTED = "[REDACTED]"
_URL_PASSWORD = re.compile(r"(?P<p>[a-zA-Z][a-zA-Z0-9+.\-]*://[^\s:/@]*:)[^\s@/]+(?=@)")
_KV = re.compile(
    r"(?P<k>\b(?:password|passwd|pwd|secret|token)\s*=\s*)(?P<q>['\"]?)[^'\"\s,;&]+(?P=q)",
    re.IGNORECASE,
)


def redact_text(text: str, known_secrets: Iterable[str] = ()) -> str:
    for secret in known_secrets:
        if secret and len(secret) >= 3:
            text = text.replace(secret, REDACTED)
    text = _URL_PASSWORD.sub(r"\g<p>" + REDACTED, text)
    return _KV.sub(r"\g<k>\g<q>" + REDACTED + r"\g<q>", text)
