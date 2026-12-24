"""A small SQL lexer: enough to read DDL reliably without executing or evaluating it."""

from __future__ import annotations

import re
from dataclasses import dataclass

_TOKEN = re.compile(
    r"""
      (?P<space>\s+)
    | (?P<comment>--[^\n]*|\#[^\n]*|/\*.*?(?:\*/|\Z))
    | (?P<dollar>\$(?P<tag>[A-Za-z_]\w*)?\$.*?(?:\$(?P=tag)?\$|\Z))
    | (?P<string>[eEnNbBxX]?'(?:\\.|''|[^'\\])*(?:'|\Z))
    | (?P<quoted>"(?:""|[^"])*(?:"|\Z)|`(?:``|[^`])*(?:`|\Z)|\[[A-Za-z_][^\]\n]*\])
    | (?P<number>\d+(?:\.\d+)?)
    | (?P<word>[^\W\d][\w$]*)
    | (?P<punct>::|<>|!=|>=|<=|\|\||[^\w\s])
    """,
    re.VERBOSE | re.DOTALL,
)


@dataclass(frozen=True)
class Token:
    kind: str  # word, quoted, string, number, punct
    text: str
    line: int

    @property
    def upper(self) -> str:
        return self.text.upper() if self.kind in ("word", "punct") else ""

    @property
    def name(self) -> str:
        """The identifier this token spells, without quotes."""
        if self.kind != "quoted":
            return self.text
        quote = self.text[0]
        body = self.text[1:-1]
        return body if quote == "[" else body.replace(quote * 2, quote)


def statements(text: str) -> list[list[Token]]:
    """Tokens of each ``;``-separated statement; comments and whitespace are dropped."""
    out: list[list[Token]] = []
    current: list[Token] = []
    line = 1
    pos = 0
    while pos < len(text):
        match = _TOKEN.match(text, pos)
        if match is None:  # cannot happen: punct matches any remaining character
            break
        kind = match.lastgroup or "punct"
        if kind == "tag":
            kind = "dollar"
        value = match.group(0)
        if kind not in ("space", "comment"):
            if value == ";":
                if current:
                    out.append(current)
                current = []
            else:
                current.append(Token("string" if kind == "dollar" else kind, value, line))
        line += value.count("\n")
        pos = match.end()
    if current:
        out.append(current)
    return out
