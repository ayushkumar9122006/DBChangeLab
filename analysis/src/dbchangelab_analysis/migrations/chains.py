"""Order discovered migrations into chains.

Alembic and Django state their parents; the other tools order by the version in the file
name. Problems (several heads, missing parents, cycles, duplicate versions) are reported,
not repaired.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Any


@dataclass
class Chain:
    tool: str
    directory: str
    paths: list[str]  # oldest first
    heads: list[str]  # paths nothing else in the chain builds on
    problems: list[str] = field(default_factory=list)


def _directory(tool: str, path: str) -> str:
    parent = PurePosixPath(path).parent
    if tool == "prisma":
        return str(parent.parent)
    if tool == "django":  # one graph across apps
        return ""
    return str(parent)


def _natural(path: str, version: str | None) -> tuple[Any, ...]:
    text = version or PurePosixPath(path).name
    return tuple(
        (0, int(p), "") if p.isdigit() else (1, 0, p) for p in re.split(r"(\d+)", text) if p
    )


def _by_parents(members: list[dict[str, Any]], tool: str, chain: Chain) -> None:
    by_revision: dict[str, str] = {}
    for m in members:
        if revision := m.get("revision"):
            if revision in by_revision:
                chain.problems.append(f"revision '{revision}' is declared by more than one file")
            by_revision[revision] = m["path"]
    parents: dict[str, list[str]] = {}
    for m in members:
        parents[m["path"]] = []
        for parent in m.get("parents") or []:
            if parent in by_revision:
                parents[m["path"]].append(by_revision[parent])
            elif tool == "django" and (parent.endswith("__first__") or parent.split(".")[0] not in {
                r.split(".")[0] for r in by_revision
            }):  # a dependency on an app outside the repository  # fmt: skip
                continue
            else:
                chain.problems.append(f"{m['path']} builds on '{parent}', which was not found")
    done: set[str] = set()
    remaining = sorted(parents)
    while remaining:
        ready = [p for p in remaining if all(x in done for x in parents[p])]
        if not ready:
            chain.problems.append("the parent references form a cycle")
            chain.paths.extend(remaining)
            break
        chain.paths.extend(ready)
        done.update(ready)
        remaining = [p for p in remaining if p not in done]
    used = {p for found in parents.values() for p in found}
    chain.heads = [p for p in chain.paths if p not in used]
    leaves_per_group = (
        [p.split("/")[-3] if p.count("/") >= 2 else "" for p in chain.heads]
        if tool == "django"
        else ["" for _ in chain.heads]
    )
    if len(leaves_per_group) != len(set(leaves_per_group)):
        chain.problems.append(
            "more than one head: the migration history has branches that were not merged"
        )


def order_migrations(migrations: Sequence[dict[str, Any]]) -> list[Chain]:
    """``migrations``: dicts with path, tool, version, revision, parents, direction."""
    groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for m in migrations:
        if m.get("direction") == "down":
            continue
        groups.setdefault((m["tool"], _directory(m["tool"], m["path"])), []).append(m)
    chains = []
    for (tool, directory), members in sorted(groups.items()):
        chain = Chain(tool, directory, [], [])
        if tool in ("alembic", "django"):
            _by_parents(members, tool, chain)
        else:
            ordered = sorted(
                members, key=lambda m: (_natural(m["path"], m.get("version")), m["path"])
            )
            chain.paths = [m["path"] for m in ordered]
            chain.heads = chain.paths[-1:]
            versions = [m.get("version") for m in ordered if m.get("version")]
            # Laravel and Entity Framework order by the whole name, so a shared time is fine.
            whole_name = tool in ("laravel", "efcore")
            if len(versions) != len(set(versions)) and not whole_name:
                chain.problems.append("two files have the same version number")
            if len(versions) != len(ordered):
                chain.problems.append("files without a version number are ordered by name")
        chains.append(chain)
    return chains
