"""Write small source trees and scan them."""

from __future__ import annotations

import textwrap
from pathlib import Path

from dbchangelab_analysis import ScanResult, scan_directory
from dbchangelab_analysis.model import Fact


def scan(tmp_path: Path, files: dict[str, str]) -> ScanResult:
    for name, content in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(content).lstrip("\n"))
    return scan_directory(tmp_path)


def facts(result: ScanResult, **match: object) -> list[Fact]:
    """Facts whose target/operation/certainty attributes equal the given values."""
    out = []
    for fact in result.facts:
        values = {
            "name": fact.target.name,
            "kind": fact.target.kind.value,
            "op": fact.operation.value,
            "certainty": fact.certainty.value,
            "path": fact.location.path,
            "line": fact.location.line,
            "engine": fact.target.engine,
        }
        if all(values[k] == v for k, v in match.items()):
            out.append(fact)
    return out


def summary(result: ScanResult) -> set[tuple[str, str, str, str]]:
    """(target name, kind, operation, certainty) of every fact."""
    return {
        (f.target.name, f.target.kind.value, f.operation.value, f.certainty.value)
        for f in result.facts
    }


def component_names(result: ScanResult, kind: str) -> set[str]:
    return {c.name for c in result.components if c.kind.value == kind}


def calls(result: ScanResult) -> set[tuple[str | None, str | None]]:
    """(caller, callee): the symbol, or the component's name where there is no symbol."""
    names = {c.id: c.name for c in result.components}
    return {
        (c.caller.symbol or names.get(c.caller.component_id or ""),
         names[c.callee.component_id] if c.kind.value == "enqueues" and c.callee.component_id
         else c.callee.symbol)
        for c in result.calls
    }  # fmt: skip
