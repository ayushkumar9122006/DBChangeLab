"""Secret redaction for logs, error messages and any outbound payload.

Redaction is deliberately conservative: false positives (over-redaction) are
acceptable, leaked credentials are not.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from typing import Any

REDACTED = "[REDACTED]"

_SENSITIVE_KEY = re.compile(
    r"(pass(word|wd|phrase)?|secret|token|api[_-]?key|private[_-]?key|credential|"
    r"authorization|cookie|session[_-]?id|dsn|access[_-]?key|client[_-]?secret)",
    re.IGNORECASE,
)

_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    # scheme://user:password@host  -> keep user, drop password
    (re.compile(r"(?P<p>[a-zA-Z][a-zA-Z0-9+.\-]*://[^\s:/@]*:)[^\s@/]+(?=@)"), r"\g<p>" + REDACTED),
    # key=value / key: value pairs for sensitive keys
    (
        re.compile(
            r"(?P<k>\b(?:password|passwd|pwd|secret|token|api[_-]?key|access[_-]?key|"
            r"client[_-]?secret)\b\s*[=:]\s*)(?P<q>['\"]?)[^'\"\s,;&]+(?P=q)",
            re.IGNORECASE,
        ),
        r"\g<k>\g<q>" + REDACTED + r"\g<q>",
    ),
    (re.compile(r"(?i)\bbearer\s+[a-z0-9._~+/\-]+=*"), "Bearer " + REDACTED),
    (re.compile(r"\b(AKIA|ASIA)[0-9A-Z]{16}\b"), REDACTED),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b"), REDACTED),
    (
        re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.S),
        REDACTED,
    ),
]


def redact_text(text: str, known_secrets: Iterable[str] = ()) -> str:
    for secret in known_secrets:
        if secret and len(secret) >= 4:
            text = text.replace(secret, REDACTED)
    for pattern, replacement in _PATTERNS:
        text = pattern.sub(replacement, text)
    return text


def is_sensitive_key(key: str) -> bool:
    return bool(_SENSITIVE_KEY.search(key))


def redact(value: Any, known_secrets: Iterable[str] = ()) -> Any:
    """Recursively redact a JSON-like structure."""
    secrets = tuple(known_secrets)
    if isinstance(value, str):
        return redact_text(value, secrets)
    if isinstance(value, Mapping):
        return {
            k: (
                REDACTED
                if isinstance(k, str) and is_sensitive_key(k) and v not in (None, "")
                else redact(v, secrets)
            )
            for k, v in value.items()
        }
    if isinstance(value, list | tuple):
        return type(value)(redact(v, secrets) for v in value)
    return value
