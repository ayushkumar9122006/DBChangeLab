"""Detectors for files analysed without a syntax tree: ``.sql`` files, Prisma schemas and
dependency manifests (package.json, pyproject.toml, requirements*.txt, setup.cfg, Pipfile)."""

from __future__ import annotations

import configparser
import json
import re
import tomllib
from pathlib import PurePosixPath

from dbchangelab_analysis import sql as sqlmod
from dbchangelab_analysis.detectors.base import Export, FileContext
from dbchangelab_analysis.libraries import (
    GO,
    MAVEN,
    NPM,
    NUGET,
    PACKAGIST,
    PYPI,
    RUBYGEMS,
    go_module,
)
from dbchangelab_analysis.migrations.sql import parse_sql_script
from dbchangelab_analysis.model import (
    Certainty,
    ComponentKind,
    Dependency,
    Family,
    MigrationFile,
    Operation,
    Target,
    TargetKind,
)
from dbchangelab_analysis.parsing import Span, StringValue

SQL_DETECTOR = "sql-file"
PRISMA_DETECTOR = "prisma-schema"
MANIFEST_DETECTOR = "manifest"
VERSIONS = {SQL_DETECTOR: "1", PRISMA_DETECTOR: "1", MANIFEST_DETECTOR: "1"}
MAX_SQL_STATEMENTS = 2000

_DOLLAR_TAG = re.compile(rb"\$([A-Za-z_][A-Za-z0-9_]*)?\$")


# -- .sql files -------------------------------------------------------------------------
def split_statements(source: bytes) -> list[tuple[int, int]]:
    """Byte ranges of SQL statements, split on ``;`` outside strings, quoted identifiers,
    comments and PostgreSQL dollar quotes."""
    ranges: list[tuple[int, int]] = []
    start = 0
    i = 0
    n = len(source)
    while i < n:
        c = source[i : i + 1]
        if c in (b"'", b'"', b"`"):
            j = i + 1
            while j < n:
                if source[j : j + 1] == c:
                    if source[j + 1 : j + 2] == c:  # doubled quote escape
                        j += 2
                        continue
                    break
                if source[j : j + 1] == b"\\" and c == b"'":
                    j += 2
                    continue
                j += 1
            i = j + 1
        elif source.startswith(b"--", i):
            end = source.find(b"\n", i)
            i = n if end < 0 else end + 1
        elif source.startswith(b"/*", i):
            end = source.find(b"*/", i + 2)
            i = n if end < 0 else end + 2
        elif c == b"$":
            match = _DOLLAR_TAG.match(source, i)
            if match:
                end = source.find(match.group(0), match.end())
                i = n if end < 0 else end + len(match.group(0))
            else:
                i += 1
        elif c == b";":
            ranges.append((start, i))
            i += 1
            start = i
        else:
            i += 1
    ranges.append((start, n))
    return [(s, e) for s, e in (_trim(source, s, e) for s, e in ranges) if e > s]


def _trim(source: bytes, start: int, end: int) -> tuple[int, int]:
    """Skip leading whitespace and comment lines so the location points at the statement."""
    while start < end:
        chunk = source[start:end]
        stripped = chunk.lstrip()
        start += len(chunk) - len(stripped)
        if stripped.startswith(b"--"):
            nl = source.find(b"\n", start)
            start = end if nl < 0 or nl >= end else nl + 1
        elif stripped.startswith(b"/*"):
            close = source.find(b"*/", start)
            start = end if close < 0 or close >= end else close + 2
        else:
            break
    while end > start and source[end - 1 : end].isspace():
        end -= 1
    return start, end


def migration_tool_for_sql(path: str) -> tuple[str, str | None] | None:
    p = PurePosixPath(path)
    name = p.name
    flyway = re.match(r"^[VUR](\d+(?:[._]\d+)*)__.+\.sql$", name)
    if flyway:
        return "flyway", flyway.group(1)
    if "migrations" in p.parts[:-1] and name == "migration.sql" and len(p.parts) >= 3:
        return "prisma", p.parts[-2].split("_")[0]
    if re.match(r"^\d+_.+\.(up|down)\.sql$", name):
        return "golang-migrate", name.split("_")[0]
    if any(part in ("migrations", "migration", "migrate") for part in p.parts[:-1]):
        version = re.match(r"^(\d+)", name)
        return "sql", version.group(1) if version else None
    return None


def detect_sql_file(ctx: FileContext) -> None:
    migration = migration_tool_for_sql(ctx.path)
    if migration is not None:
        tool, version = migration
        name = PurePosixPath(ctx.path).name
        down = name.endswith(".down.sql") or (tool == "flyway" and name.startswith("U"))
        script = parse_sql_script(
            ctx.source.decode("utf-8", errors="replace"),
            in_transaction=True if tool == "flyway" else None,
        )
        ctx.migrations.append(
            MigrationFile(
                path=ctx.path, tool=tool, version=version, language="sql",
                direction="down" if down else "up", operations=script.operations,
            )
        )  # fmt: skip
        ctx.component(
            ComponentKind.MIGRATION, PurePosixPath(ctx.path).name, Span.of(ctx.source, 0, len(ctx.source)),
            tool, None, version=version,
        )  # fmt: skip
    statements = split_statements(ctx.source)
    if len(statements) > MAX_SQL_STATEMENTS:
        ctx.notes.append(
            f"{len(statements)} statements; only the first {MAX_SQL_STATEMENTS} were analysed"
        )
        statements = statements[:MAX_SQL_STATEMENTS]
    for start, end in statements:
        statement = ctx.source[start:end].decode("utf-8", errors="replace")
        if not sqlmod.looks_like_sql(statement):
            continue
        ctx.sql_facts(
            SQL_DETECTOR, Span.of(ctx.source, start, end), None,
            StringValue(statement, False, parameterised=bool(re.search(r"\$\d+|:\w+|\?", statement))),
            "statement in a .sql file" + (" (migration)" if migration else ""),
        )  # fmt: skip


# -- Prisma schema ----------------------------------------------------------------------
_BLOCK = re.compile(rb"^[ \t]*(model|datasource|view)[ \t]+(\w+)[ \t]*\{", re.MULTILINE)
_PROVIDERS = {
    "postgresql": ("postgresql", Family.RELATIONAL), "postgres": ("postgresql", Family.RELATIONAL),
    "cockroachdb": ("cockroachdb", Family.RELATIONAL), "mysql": ("mysql", Family.RELATIONAL),
    "sqlite": ("sqlite", Family.RELATIONAL), "sqlserver": ("sqlserver", Family.RELATIONAL),
    "mongodb": ("mongodb", Family.DOCUMENT),
}  # fmt: skip


def _blocks(source: bytes) -> list[tuple[str, str, int, int, bytes]]:
    """(kind, name, start, end, body) for each top-level block, matching braces."""
    out = []
    for match in _BLOCK.finditer(source):
        depth = 0
        i = match.end() - 1
        while i < len(source):
            ch = source[i : i + 1]
            if ch == b"{":
                depth += 1
            elif ch == b"}":
                depth -= 1
                if depth == 0:
                    break
            elif ch == b'"':
                close = source.find(b'"', i + 1)
                i = len(source) if close < 0 else close
            elif source.startswith(b"//", i):
                nl = source.find(b"\n", i)
                i = len(source) if nl < 0 else nl
            i += 1
        body = source[match.end() : i]
        out.append(
            (
                match.group(1).decode(),
                match.group(2).decode(),
                match.start(),
                min(i + 1, len(source)),
                body,
            )
        )
    return out


def detect_prisma(ctx: FileContext) -> None:
    blocks = _blocks(ctx.source)
    engine: str | None = None
    family = Family.RELATIONAL
    for kind, _, _, _, body in blocks:
        if kind == "datasource":
            provider = re.search(rb'provider\s*=\s*"(\w+)"', body)
            if provider and provider.group(1).decode() in _PROVIDERS:
                engine, family = _PROVIDERS[provider.group(1).decode()]
    models = {name for kind, name, *_ in blocks if kind in ("model", "view")}
    target_kind = TargetKind.COLLECTION if family == Family.DOCUMENT else TargetKind.TABLE
    for kind, name, start, end, body in blocks:
        if kind not in ("model", "view"):
            continue
        mapped = re.search(rb'^\s*@@map\(\s*(?:name\s*:\s*)?"([^"]+)"', body, re.MULTILINE)
        fields: list[str] = []
        field_map: dict[str, str] = {}  # Prisma field name -> column / document field
        relations: dict[str, str] = {}  # relation field -> related model
        for raw in body.decode("utf-8", errors="replace").splitlines():
            line = raw.split("//", 1)[0].strip()
            if not line or line.startswith("@@"):
                continue
            parts = line.split()
            if len(parts) < 2:
                continue
            base_type = parts[1].rstrip("?[]")
            if base_type in models:  # relation field, not a column
                relations[parts[0]] = base_type
                continue
            column = re.search(r'@map\(\s*(?:name\s*:\s*)?"([^"]+)"', line)
            field_map[parts[0]] = column.group(1) if column else parts[0]
            fields.append(field_map[parts[0]])
        span = Span.of(ctx.source, start, end)
        if mapped:
            table, certainty, reason = (
                mapped.group(1).decode(),
                Certainty.EXACT,
                "@@map declares the name",
            )
        else:
            table, certainty, reason = name, Certainty.INFERRED, "Prisma default: the model name"
        comp = ctx.component(
            ComponentKind.ORM_MODEL, name, span, "prisma", name, certainty=certainty, target=table,
            target_kind=target_kind.value, fields=fields, family=family.value,
            field_map=field_map, relations=relations or None, view=kind == "view" or None,
        )  # fmt: skip
        fact = ctx.fact(
            PRISMA_DETECTOR, span, name,
            Target(kind=target_kind, name=table, family=family, engine=engine, fields=fields),
            Operation.MAPS, certainty, f"prisma {kind} {name}: {reason}",
        )  # fmt: skip
        fact.component_id = comp.id


# -- manifests --------------------------------------------------------------------------
_REQ_NAME = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)\s*(\[[^\]]*\])?\s*(.*)$")


def _normalise(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _dependency(ctx: FileContext, ecosystem: str, name: str, version: str | None) -> None:
    lib = (NPM if ecosystem == "npm" else PYPI).get(
        name if ecosystem == "npm" else _normalise(name)
    )
    if lib is None:
        return
    needle = (f'"{name}"' if ecosystem == "npm" else name).encode()
    offset = ctx.source.find(needle)
    offset = max(offset, 0)
    ctx.dependencies.append(
        Dependency(
            name=name if ecosystem == "npm" else _normalise(name), ecosystem=ecosystem,
            category=lib.category, engine=lib.engine, family=lib.family,
            version=(version or "").strip().split(";")[0].strip() or None, source="manifest",
            location=ctx.location(Span.of(ctx.source, offset, offset + len(needle)), None),
        )
    )  # fmt: skip


def _pep508(ctx: FileContext, requirement: str) -> None:
    requirement = requirement.split("#", 1)[0].strip()
    if not requirement or requirement.startswith(("-", "git+", "http:", "https:", "file:")):
        return
    match = _REQ_NAME.match(requirement)
    if match:
        _dependency(ctx, "pypi", match.group(1), match.group(3) or None)


KNOWN = {
    "maven": MAVEN, "go": GO, "nuget": NUGET, "rubygems": RUBYGEMS, "packagist": PACKAGIST,
}  # fmt: skip
_NUGET_REFERENCE = re.compile(r"<(?:PackageReference|PackageVersion|package)\s[^>]*>", re.I)
_GEM = re.compile(r"""^\s*gem\s*\(?\s*["']([\w.-]+)["'](?:\s*,\s*["']([^"']+)["'])?""", re.M)
_POM_DEPENDENCY = re.compile(r"<dependency>(.*?)</dependency>", re.S)
_GRADLE_DEPENDENCY = re.compile(r"""["'][\w.-]+:([\w.-]+)(?::([\w.+-]+))?["']""")
_GO_REQUIRE = re.compile(r"^\s*(?:require\s+)?([\w.-]+\.[\w-]+/\S+)\s+(v\S+)", re.M)
_GO_MODULE = re.compile(r"^module\s+(\S+)", re.M)


def _known(ctx: FileContext, ecosystem: str, name: str, version: str | None, offset: int) -> None:
    lib = KNOWN[ecosystem].get(name)
    if lib is None:
        return
    span = Span.of(ctx.source, offset, offset + 1)
    ctx.dependencies.append(
        Dependency(
            name=name, ecosystem=ecosystem, category=lib.category, engine=lib.engine,
            family=lib.family, version=version, source="manifest",
            location=ctx.location(span, None),
        )
    )  # fmt: skip


def _text_manifest(ctx: FileContext, name: str, text: str) -> None:
    """Read as text: neither XML entities nor Gradle or Ruby code is evaluated."""

    def offset(position: int) -> int:
        return len(text[:position].encode())

    if name == "go.mod":
        if module := _GO_MODULE.search(text):
            ctx.exports["module"] = Export("go_module", "", None, module[1])
        for found in _GO_REQUIRE.finditer(text):
            _known(ctx, "go", go_module(found[1]) or "", found[2], offset(found.start(1)))
    elif name == "Gemfile":
        for found in _GEM.finditer(text):
            _known(ctx, "rubygems", found[1], found[2], offset(found.start(1)))
    elif ctx.language == "dotnet-manifest":
        for found in _NUGET_REFERENCE.finditer(text):
            package = re.search(r"""\b(?:Include|id)\s*=\s*["']([^"']+)""", found[0], re.I)
            version = re.search(r"""\bVersion\s*=\s*["']([^"']+)""", found[0], re.I)
            if package:
                stated = version[1] if version else None
                _known(ctx, "nuget", package[1], stated, offset(found.start()))
    elif name == "pom.xml":
        for block in _POM_DEPENDENCY.finditer(text):
            artifact = re.search(r"<artifactId>\s*([^<\s]+)", block[1])
            version = re.search(r"<version>\s*([^<\s]+)", block[1])
            if artifact:
                stated = version[1] if version else None
                _known(ctx, "maven", artifact[1], stated, offset(block.start()))
    else:
        for found in _GRADLE_DEPENDENCY.finditer(text):
            _known(ctx, "maven", found[1], found[2], offset(found.start()))


def detect_manifest(ctx: FileContext) -> None:
    name = PurePosixPath(ctx.path).name
    text = ctx.source.decode("utf-8", errors="replace")
    if ctx.language in ("java-manifest", "go-manifest", "ruby-manifest", "dotnet-manifest"):
        _text_manifest(ctx, name, text)
        return
    try:
        if name == "composer.json":
            data = json.loads(text)
            for section in ("require", "require-dev"):
                deps = data.get(section) if isinstance(data, dict) else None
                for dep, version in deps.items() if isinstance(deps, dict) else ():
                    at = len(text[: max(text.find(f'"{dep}"'), 0)].encode())
                    _known(ctx, "packagist", dep, version if isinstance(version, str) else None, at)
        elif name == "package.json":
            data = json.loads(text)
            for section in (
                "dependencies",
                "devDependencies",
                "peerDependencies",
                "optionalDependencies",
            ):
                deps = data.get(section) if isinstance(data, dict) else None
                if isinstance(deps, dict):
                    for dep, version in deps.items():
                        _dependency(ctx, "npm", dep, version if isinstance(version, str) else None)
        elif name.lower().startswith("requirements"):
            for line in text.splitlines():
                _pep508(ctx, line)
        elif name in ("pyproject.toml", "Pipfile"):
            data = tomllib.loads(text)
            project = data.get("project", {})
            for req in project.get("dependencies", []) or []:
                _pep508(ctx, str(req))
            for reqs in (project.get("optional-dependencies", {}) or {}).values():
                for req in reqs:
                    _pep508(ctx, str(req))
            for reqs in (data.get("dependency-groups", {}) or {}).values():
                for req in reqs:
                    if isinstance(req, str):
                        _pep508(ctx, req)
            tables = [data.get("packages", {}), data.get("dev-packages", {})]
            poetry = data.get("tool", {}).get("poetry", {})
            tables += [poetry.get("dependencies", {}), poetry.get("dev-dependencies", {})]
            tables += [g.get("dependencies", {}) for g in (poetry.get("group", {}) or {}).values()]
            for table in tables:
                for dep, spec in (table or {}).items():
                    version = (
                        spec
                        if isinstance(spec, str)
                        else (spec.get("version") if isinstance(spec, dict) else None)
                    )
                    if dep.lower() != "python":
                        _dependency(ctx, "pypi", dep, version)
        elif name == "setup.cfg":
            parser = configparser.ConfigParser(interpolation=None)
            parser.read_string(text)
            if parser.has_option("options", "install_requires"):
                for line in parser.get("options", "install_requires").splitlines():
                    _pep508(ctx, line)
    except (ValueError, tomllib.TOMLDecodeError, configparser.Error) as exc:
        ctx.notes.append(f"manifest could not be parsed: {type(exc).__name__}")
