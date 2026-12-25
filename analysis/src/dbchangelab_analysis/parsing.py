"""Tree-sitter parsers and helpers shared by the detectors.

Tree-sitter is error-tolerant: a file with syntax errors still yields a tree, and the
number of error nodes is reported so findings from broken files can be judged.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator
from dataclasses import dataclass
from functools import cache
from typing import Protocol

import tree_sitter_c_sharp
import tree_sitter_go
import tree_sitter_java
import tree_sitter_javascript
import tree_sitter_kotlin
import tree_sitter_php
import tree_sitter_python
import tree_sitter_ruby
import tree_sitter_typescript
from tree_sitter import Language, Node, Parser, Tree

# Stands in for an interpolated (runtime) value when a string is reconstructed. It parses as
# an identifier in SQL and survives sqlglot, so dynamic table names can be recognised.
DYNAMIC = "__dbcl_dyn__"


@cache
def _language(name: str) -> Language:
    if name == "python":
        return Language(tree_sitter_python.language())
    if name == "javascript":
        return Language(tree_sitter_javascript.language())
    if name == "typescript":
        return Language(tree_sitter_typescript.language_typescript())
    if name == "tsx":
        return Language(tree_sitter_typescript.language_tsx())
    if name == "java":
        return Language(tree_sitter_java.language())
    if name == "go":
        return Language(tree_sitter_go.language())
    if name == "kotlin":
        return Language(tree_sitter_kotlin.language())
    if name == "csharp":
        return Language(tree_sitter_c_sharp.language())
    if name == "ruby":
        return Language(tree_sitter_ruby.language())
    if name == "php":
        return Language(tree_sitter_php.language_php())
    raise ValueError(f"no parser for {name}")


def parse(language: str, source: bytes) -> Tree:
    return Parser(_language(language)).parse(source)


def count_errors(node: Node) -> int:
    if not node.has_error:
        return 0
    total = 0
    stack = [node]
    while stack:
        n = stack.pop()
        if n.is_error or n.is_missing:
            total += 1
            continue
        if n.has_error:
            stack.extend(n.children)
    return total


def text(node: Node | None) -> str:
    if node is None or node.text is None:
        return ""
    return node.text.decode("utf-8", errors="replace")


def walk(node: Node) -> Iterator[Node]:
    """Pre-order traversal without recursion."""
    stack = [node]
    while stack:
        n = stack.pop()
        yield n
        stack.extend(reversed(n.children))


class Locatable(Protocol):
    """Anything with a byte range and (row, column) points: a tree-sitter node or a Span."""

    @property
    def start_byte(self) -> int: ...
    @property
    def end_byte(self) -> int: ...
    @property
    def start_point(self) -> tuple[int, int]: ...
    @property
    def end_point(self) -> tuple[int, int]: ...


@dataclass(frozen=True)
class Span:
    """A region of a file analysed without a syntax tree (SQL files, schemas, manifests)."""

    start_byte: int
    end_byte: int
    start_point: tuple[int, int]
    end_point: tuple[int, int]

    @classmethod
    def of(cls, source: bytes, start: int, end: int) -> Span:
        def point(offset: int) -> tuple[int, int]:
            row = source.count(b"\n", 0, offset)
            return row, offset - (source.rfind(b"\n", 0, offset) + 1)

        return cls(start, end, point(start), point(max(start, end - 1)))


def line_of(node: Locatable) -> tuple[int, int, int]:
    return node.start_point[0] + 1, node.end_point[0] + 1, node.start_point[1]


@dataclass
class StringValue:
    """A string reconstructed from source. ``dynamic`` parts are replaced by ``DYNAMIC``."""

    value: str
    dynamic: bool = False
    # True when interpolations are bind parameters (tagged SQL templates), not text.
    parameterised: bool = False


_JS_ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "0": "\0", "b": "\b", "f": "\f", "v": "\v"}


def _js_escape(seq: str) -> str:
    body = seq[1:]
    if body in _JS_ESCAPES:
        return _JS_ESCAPES[body]
    if body.startswith("u") or body.startswith("x"):
        digits = body.strip("u{}x")
        try:
            return chr(int(digits, 16))
        except ValueError:
            return ""
    return body


def js_string(
    node: Node | None, constants: dict[str, StringValue] | None = None
) -> StringValue | None:
    """Value of a JS/TS string expression, or None when it is not string-like."""
    if node is None:
        return None
    kind = node.type
    if kind == "string":
        parts = []
        for child in node.named_children:
            if child.type == "string_fragment":
                parts.append(text(child))
            elif child.type == "escape_sequence":
                parts.append(_js_escape(text(child)))
        return StringValue("".join(parts))
    if kind == "template_string":
        parts = []
        dynamic = False
        for child in node.named_children:
            if child.type == "string_fragment":
                parts.append(text(child))
            elif child.type == "escape_sequence":
                parts.append(_js_escape(text(child)))
            elif child.type == "template_substitution":
                parts.append(DYNAMIC)
                dynamic = True
        return StringValue("".join(parts), dynamic)
    if kind == "binary_expression" and text(node.child_by_field_name("operator")) == "+":
        left = node.child_by_field_name("left")
        right = node.child_by_field_name("right")
        lv = js_string(left, constants) if left else None
        rv = js_string(right, constants) if right else None
        if lv is None and rv is None:
            return None
        lv = lv or StringValue(DYNAMIC, True)
        rv = rv or StringValue(DYNAMIC, True)
        return StringValue(lv.value + rv.value, lv.dynamic or rv.dynamic)
    if kind == "parenthesized_expression" and node.named_children:
        return js_string(node.named_children[0], constants)
    if kind == "identifier" and constants and text(node) in constants:
        return constants[text(node)]
    return None


def py_string(
    node: Node | None, constants: dict[str, StringValue] | None = None
) -> StringValue | None:
    """Value of a Python string expression, or None when it is not string-like."""
    if node is None:
        return None
    kind = node.type
    if kind == "string":
        start = node.child(0)
        prefix = text(start).lower() if start is not None else ""
        if "f" not in prefix:
            try:
                value = ast.literal_eval(text(node))
            except (ValueError, SyntaxError, MemoryError, RecursionError):
                return None
            if isinstance(value, bytes):
                value = value.decode("utf-8", errors="replace")
            return StringValue(str(value)) if isinstance(value, str) else None
        parts = []
        dynamic = False
        for child in node.named_children:
            if child.type == "string_content":
                parts.append(text(child))
            elif child.type == "escape_sequence":
                try:
                    parts.append(ast.literal_eval('"' + text(child) + '"'))
                except (ValueError, SyntaxError):
                    parts.append(text(child))
            elif child.type == "interpolation":
                parts.append(DYNAMIC)
                dynamic = True
        return StringValue("".join(parts).replace("{{", "{").replace("}}", "}"), dynamic)
    if kind == "concatenated_string":
        values = [py_string(c, constants) for c in node.named_children]
        if any(v is None for v in values):
            return None
        return StringValue(
            "".join(v.value for v in values if v), any(v.dynamic for v in values if v)
        )
    if kind == "binary_operator":
        op = text(node.child_by_field_name("operator"))
        left = node.child_by_field_name("left")
        right = node.child_by_field_name("right")
        lv = py_string(left, constants) if left else None
        if op == "+":
            rv = py_string(right, constants) if right else None
            if lv is None and rv is None:
                return None
            lv = lv or StringValue(DYNAMIC, True)
            rv = rv or StringValue(DYNAMIC, True)
            return StringValue(lv.value + rv.value, lv.dynamic or rv.dynamic)
        if op == "%" and lv is not None:
            # printf-style formatting into the text itself (not bind parameters)
            return StringValue(PERCENT.sub(DYNAMIC, lv.value), True)
        return None
    if kind == "call":
        fn = node.child_by_field_name("function")
        if fn is not None and fn.type == "attribute":
            attr = text(fn.child_by_field_name("attribute"))
            obj = fn.child_by_field_name("object")
            if attr == "format" and obj is not None:
                base = py_string(obj, constants)
                if base is not None:
                    return StringValue(_BRACES.sub(DYNAMIC, base.value), True)
        return None
    if kind == "parenthesized_expression" and node.named_children:
        return py_string(node.named_children[0], constants)
    if kind == "identifier" and constants and text(node) in constants:
        return constants[text(node)]
    return None


PERCENT = re.compile(r"%(?:\([^)]*\))?[sdifr]")
_BRACES = re.compile(r"\{[^{}]*\}")
