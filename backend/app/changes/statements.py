"""Whether two SQL texts are the same statements, ignoring layout, comments and keyword case."""

from __future__ import annotations

import hashlib
import json

from sqlglot.dialects.dialect import Dialect
from sqlglot.errors import SqlglotError
from sqlglot.tokenizer_core import TokenType

DIALECTS = {"postgresql": "postgres", "mysql": "mysql", "mariadb": "mysql", "sqlite": "sqlite"}


def statement_hashes(sql: str, engine: str) -> list[str] | None:
    """One hash per statement; None when the text cannot be read."""
    try:
        tokens = Dialect.get_or_raise(DIALECTS[engine]).tokenize(sql)
    except (SqlglotError, KeyError):
        return None
    statements: list[list[tuple[str, str]]] = [[]]
    for token in tokens:
        if token.token_type is TokenType.SEMICOLON:
            statements.append([])
            continue
        quoted = token.token_type in (TokenType.STRING, TokenType.IDENTIFIER)
        text = token.text if quoted else token.text.upper()
        statements[-1].append((token.token_type.name, text))
    return [hashlib.sha256(json.dumps(s).encode()).hexdigest() for s in statements if s] or None
