"""Scan a checked-out repository: inventory, parse, detect, resolve models across files,
attach facts to the components that contain them."""

from __future__ import annotations

import hashlib
import posixpath
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

from dbchangelab_analysis.detectors import files as file_detectors
from dbchangelab_analysis.detectors import javascript, python
from dbchangelab_analysis.detectors.base import Export, FileContext, short_hash
from dbchangelab_analysis.inventory import ANALYZED_LANGUAGES, InventoryLimits, walk
from dbchangelab_analysis.model import (
    Certainty,
    Component,
    ComponentKind,
    Diagnostic,
    Fact,
    FileRecord,
    FileStatus,
    Operation,
    ScanResult,
    Target,
    TargetKind,
)
from dbchangelab_analysis.parsing import count_errors, parse

ANALYZER_VERSION = "0.4.1"
DETECTORS = {
    python.DETECTOR: python.VERSION,
    javascript.DETECTOR: javascript.VERSION,
    **file_detectors.VERSIONS,
}
TREE_LANGUAGES = {"python", "javascript", "typescript", "tsx"}
MANIFEST_LANGUAGES = {"npm-manifest", "python-manifest", "python-requirements"}

LIMITATIONS = [
    "Static analysis only: code is never executed. Queries assembled at runtime are reported "
    "with 'inferred' or 'uncertain' certainty, or not at all when no static text remains.",
    "Supported languages: Python, JavaScript, TypeScript (incl. JSX/TSX), SQL files, Prisma "
    "schemas. Other languages are counted but not analysed.",
    "Recognised libraries are listed in the source-analysis documentation; data access through "
    "other libraries, internal wrappers or code generation is not detected.",
    "Names resolved through framework conventions (default table names, model references "
    "across files) are 'inferred': the deployed schema may differ.",
    "Facts describe what the code can access, not what runs in production or how often.",
]


class ScanCancelled(Exception):
    """Raised when the monitor reports cancellation; no partial result is returned."""


@dataclass(frozen=True)
class ScanOptions:
    limits: InventoryLimits = field(default_factory=InventoryLimits)
    time_limit_s: float | None = None


@dataclass
class ScanMonitor:
    """Callbacks for progress and cooperative cancellation (both optional)."""

    progress: Callable[[int, int], None] | None = None
    cancelled: Callable[[], bool] | None = None
    every: int = 50


def _parse_tree_file(ctx: FileContext) -> int:
    tree = parse(ctx.language, ctx.source)
    root = tree.root_node
    if ctx.language == "python":
        python.detect(ctx, root)
    else:
        javascript.detect(ctx, root)
    return count_errors(root)


def _analyse(ctx: FileContext) -> int:
    if ctx.language in TREE_LANGUAGES:
        return _parse_tree_file(ctx)
    if ctx.language == "sql":
        file_detectors.detect_sql_file(ctx)
    elif ctx.language == "prisma":
        file_detectors.detect_prisma(ctx)
    elif ctx.language in MANIFEST_LANGUAGES:
        file_detectors.detect_manifest(ctx)
    return 0


def scan_directory(
    root: Path, options: ScanOptions | None = None, monitor: ScanMonitor | None = None
) -> ScanResult:
    options = options or ScanOptions()
    monitor = monitor or ScanMonitor()
    limits = options.limits
    started = time.monotonic()
    result = ScanResult(analyzer_version=ANALYZER_VERSION, detectors=dict(DETECTORS))

    # Ask for one entry more than allowed to know whether the limit cut the inventory.
    entries = list(
        walk(
            root,
            InventoryLimits(limits.max_files + 1, limits.max_file_bytes, limits.max_total_bytes),
        )
    )
    countable = [e for e in entries if not e.sensitive]
    if len(countable) > limits.max_files:
        cut = entries.index(countable[limits.max_files])
        entries = entries[:cut]
        result.complete = False
        result.diagnostics.append(
            Diagnostic(path=None, level="warning", message=f"file limit reached: only the first {limits.max_files} files were scanned")
        )  # fmt: skip

    contexts: list[FileContext] = []
    total_bytes = 0
    for index, entry in enumerate(entries):
        if index % monitor.every == 0:
            if monitor.cancelled is not None and monitor.cancelled():
                raise ScanCancelled
            if monitor.progress is not None:
                monitor.progress(index, len(entries))
        if options.time_limit_s is not None and time.monotonic() - started > options.time_limit_s:
            result.complete = False
            result.diagnostics.append(
                Diagnostic(path=None, level="warning",
                           message=f"time limit reached after {index} of {len(entries)} files; the rest were not analysed")
            )  # fmt: skip
            break
        result.languages[entry.language] = result.languages.get(entry.language, 0) + 1
        record = FileRecord(
            path=entry.path, language=entry.language, size=entry.size, status=FileStatus.ANALYZED
        )
        result.files.append(record)
        if entry.sensitive:
            record.status = FileStatus.SKIPPED_SENSITIVE  # never opened
            continue
        if entry.language not in ANALYZED_LANGUAGES:
            record.status = FileStatus.NOT_ANALYZED
            continue
        if entry.size > limits.max_file_bytes:
            record.status = FileStatus.SKIPPED_LARGE
            continue
        if entry.path.endswith((".min.js", ".min.mjs", ".bundle.js")):
            record.status = FileStatus.SKIPPED_GENERATED
            continue
        if total_bytes + entry.size > limits.max_total_bytes:
            result.complete = False
            record.status = FileStatus.SKIPPED_LARGE
            result.diagnostics.append(
                Diagnostic(path=entry.path, level="warning", message="total size limit reached; file not analysed")
            )  # fmt: skip
            continue
        try:
            source = entry.absolute.read_bytes()
        except OSError as exc:
            record.status = FileStatus.FAILED
            result.diagnostics.append(
                Diagnostic(
                    path=entry.path, level="warning", message=f"unreadable: {type(exc).__name__}"
                )
            )
            continue
        total_bytes += len(source)
        if b"\x00" in source[:8192]:
            record.status = FileStatus.SKIPPED_BINARY
            continue
        record.sha256 = hashlib.sha256(source).hexdigest()
        ctx = FileContext(path=entry.path, language=entry.language, source=source)
        try:
            errors = _analyse(ctx)
        except RecursionError:
            record.status = FileStatus.FAILED
            result.diagnostics.append(
                Diagnostic(path=entry.path, level="warning", message="nesting too deep to analyse")
            )
            continue
        except Exception as exc:  # a detector bug must not abort the scan, nor be hidden
            record.status = FileStatus.FAILED
            result.diagnostics.append(
                Diagnostic(path=entry.path, level="warning", message=f"analysis failed: {type(exc).__name__}")
            )  # fmt: skip
            continue
        if errors:
            record.status = FileStatus.PARSE_ERRORS
            record.error_nodes = errors
            result.diagnostics.append(
                Diagnostic(path=entry.path, level="info",
                           message=f"{errors} syntax error node(s); results come from the recovered tree")
            )  # fmt: skip
        for note in ctx.notes:
            result.diagnostics.append(Diagnostic(path=entry.path, level="info", message=note))
        contexts.append(ctx)

    if monitor.progress is not None:
        monitor.progress(len(entries), len(entries))
    contexts = _second_pass(contexts, result)
    _resolve_models(contexts)
    for ctx in contexts:
        _attach(ctx)
        result.components.extend(ctx.components)
        result.facts.extend(ctx.facts)
        result.dependencies.extend(ctx.dependencies)
        result.migrations.extend(ctx.migrations)

    skipped = {
        lang: count for lang, count in result.languages.items()
        if lang not in ANALYZED_LANGUAGES and lang != "sensitive"
    }  # fmt: skip
    result.limitations = list(LIMITATIONS)
    if skipped:
        listed = ", ".join(f"{lang} ({count})" for lang, count in sorted(skipped.items()))
        result.limitations.append(
            f"Files counted but not analysed (no analyser in this release): {listed}."
        )
    result.components.sort(key=lambda c: (c.location.path, c.location.line, c.kind.value, c.name))
    result.facts.sort(
        key=lambda f: (
            f.location.path,
            f.location.line,
            f.location.column,
            f.target.name,
            f.operation.value,
        )
    )
    result.dependencies.sort(key=lambda d: (d.ecosystem, d.name, d.source, d.location.path))
    result.migrations.sort(key=lambda m: m.path)
    result.duration_ms = round((time.monotonic() - started) * 1000, 1)
    return result


JS_EXTENSIONS = (".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs")


def resolve_module(importer: str, language: str, module: str, paths: set[str]) -> str | None:
    """Path of the scanned file a local import refers to, or None (library or not found)."""
    directory = PurePosixPath(importer).parent
    if language == "python":
        level = len(module) - len(module.lstrip("."))
        parts = [p for p in module.lstrip(".").split(".") if p]
        if level:
            base = directory
            for _ in range(level - 1):
                base = base.parent
            bases = [base]
        else:
            bases = [directory, *directory.parents]
        for base in bases:
            stem = base.joinpath(*parts) if parts else base
            for candidate in (f"{stem}.py", f"{stem}/__init__.py"):
                normal = posixpath.normpath(candidate)
                if normal in paths:
                    return normal
        return None
    if not module.startswith("."):
        return None
    js_stem = posixpath.normpath(posixpath.join(str(directory), module))
    for ext in JS_EXTENSIONS:
        if js_stem.endswith(ext):
            js_stem = js_stem[: -len(ext)]
            break
    for found in [
        *(js_stem + ext for ext in JS_EXTENSIONS),
        *(f"{js_stem}/index{ext}" for ext in JS_EXTENSIONS),
    ]:
        if found in paths:
            return found
    return None


def _second_pass(contexts: list[FileContext], result: ScanResult) -> list[FileContext]:
    """Re-analyse files that import database clients from other scanned modules, so that
    ``from app.db import cache`` / ``import { redis } from './clients'`` are recognised.
    One level of import is followed; re-exports of re-exports are not."""
    by_path = {ctx.path: ctx for ctx in contexts}
    paths = set(by_path)
    out: list[FileContext] = []
    for ctx in contexts:
        seeds: dict[str, Export] = {}
        for local, (module, name) in ctx.local_imports.items():
            target = resolve_module(ctx.path, ctx.language, module, paths)
            if target is None or target == ctx.path:
                continue
            export = by_path[target].exports.get(name)
            if export is not None:
                seeds[local] = export
        if not seeds:
            out.append(ctx)
            continue
        fresh = FileContext(path=ctx.path, language=ctx.language, source=ctx.source, seeds=seeds)
        try:
            _analyse(fresh)
        except Exception as exc:  # keep the first-pass result, but say so
            result.diagnostics.append(
                Diagnostic(path=ctx.path, level="warning",
                           message=f"cross-file analysis failed ({type(exc).__name__}); single-file results kept")
            )  # fmt: skip
            out.append(ctx)
            continue
        out.append(fresh)
    return out


@dataclass
class _ModelDef:
    framework: str
    name: str
    target: Target
    certainty: Certainty
    path: str
    line: int
    attributes: dict[str, Any]


def _registry(contexts: list[FileContext]) -> list[_ModelDef]:
    defs: list[_ModelDef] = []
    for ctx in contexts:
        by_id: dict[str, Component] = {
            c.id: c for c in ctx.components if c.kind == ComponentKind.ORM_MODEL
        }
        for fact in ctx.facts:
            comp = by_id.get(fact.component_id or "")
            if fact.operation == Operation.MAPS and comp is not None:
                defs.append(
                    _ModelDef(
                        comp.framework,
                        comp.name,
                        fact.target,
                        fact.certainty,
                        ctx.path,
                        comp.location.line,
                        comp.attributes,
                    )
                )
    return defs


def _lookup(defs: list[_ModelDef], framework: str, model: str) -> list[_ModelDef]:
    def same(d: _ModelDef) -> bool:
        if framework == "prisma" and d.framework == "prisma":
            return d.name[:1].lower() + d.name[1:] == model[:1].lower() + model[1:]
        if framework == "django" and d.framework == "django":  # migrations use lower case
            return d.name.lower() == model.lower()
        return d.name == model

    exact = [d for d in defs if d.framework == framework and same(d)]
    if exact:
        return exact
    # Same name under another framework (e.g. a SQLModel class used through SQLAlchemy's
    # select()); ambiguity is detected by the caller.
    return [d for d in defs if same(d)]


def _model_fields(d: _ModelDef, used: list[str]) -> list[str]:
    """Translate field names through the model's mapping where it has one (Prisma
    ``@map``); names the model does not declare (relations, operators) are dropped."""
    field_map = d.attributes.get("field_map")
    if not isinstance(field_map, dict):
        return used
    return list(dict.fromkeys(field_map[f] for f in used if f in field_map))


def _relation_facts(
    defs: list[_ModelDef], d: _ModelDef, fact: Fact, names: list[str]
) -> list[Fact]:
    """Reads of related models through relation filters or ``include``."""
    relations = d.attributes.get("relations")
    if not isinstance(relations, dict):
        return []
    out: list[Fact] = []
    for name in names:
        related = relations.get(name)
        matches = _lookup(defs, d.framework, related) if isinstance(related, str) else []
        if len({(m.target.kind, m.target.name) for m in matches}) != 1:
            continue
        m = matches[0]
        out.append(
            fact.model_copy(
                update={
                    "id": short_hash(fact.id, name),
                    "target": m.target.model_copy(update={"fields": []}),
                    "operation": Operation.READ,
                    "certainty": Certainty.INFERRED,
                    "reason": f"relation '{name}' of {d.name} used in the same call; model "
                    f"{m.name} resolved to {m.target.kind.value} '{m.target.name}' ({m.path}:{m.line})",
                    "query": None,
                    "query_sha256": None,
                }
            )
        )
    return out


def _resolve_models(contexts: list[FileContext]) -> None:
    defs = _registry(contexts)
    for ctx in contexts:
        if not ctx.model_refs:
            continue
        kept: list[Fact] = []
        for fact in ctx.facts:
            ref = ctx.model_refs.get(fact.id)
            if ref is None:
                kept.append(fact)
                continue
            framework, model, strict = ref
            matches = _lookup(defs, framework, model)
            targets = {(d.target.kind, d.target.name) for d in matches}
            if len(targets) == 1:
                d = matches[0]
                fields = _model_fields(d, fact.target.fields or [])
                fact.target = d.target.model_copy(update={"fields": fields})
                fact.certainty = Certainty.INFERRED
                fact.reason += (
                    f"; model {d.name} resolved to {d.target.kind.value} '{d.target.name}'"
                    f" ({d.path}:{d.line}, {d.certainty.value})"
                )
                kept.append(fact)
                kept.extend(_relation_facts(defs, d, fact, ctx.relation_refs.get(fact.id, [])))
            elif strict:
                fact.certainty = Certainty.UNCERTAIN
                fact.target = Target(
                    kind=TargetKind.MODEL,
                    name=model,
                    family=fact.target.family,
                    fields=fact.target.fields,
                )
                fact.reason += (
                    "; the model maps to several different objects in the scanned files"
                    if targets
                    else "; the model's definition was not found in the scanned files"
                )
                kept.append(fact)
            # Heuristic references (e.g. Name.objects.filter) to unknown models are dropped:
            # without a definition there is no evidence that they touch a database.
        ctx.facts = kept


def _attach(ctx: FileContext) -> None:
    """Link each fact to the innermost endpoint/job/migration whose span contains it."""
    holders = [
        c
        for c in ctx.components
        if c.kind in (ComponentKind.ENDPOINT, ComponentKind.JOB, ComponentKind.MIGRATION)
    ]
    if not holders:
        return
    for fact in ctx.facts:
        if fact.component_id is not None:
            continue
        containing = [c for c in holders if c.span[0] <= fact.offset < c.span[1]]
        if containing:
            fact.component_id = min(containing, key=lambda c: c.span[1] - c.span[0]).id
