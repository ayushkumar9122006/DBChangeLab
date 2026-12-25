"""File inventory: which files exist, in which language, and which are analysed.

Vendored and generated directories are skipped, as are files that commonly hold secrets
(their content is never read). Symbolic links are never followed.
"""

from __future__ import annotations

import fnmatch
import os
import stat
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

EXCLUDED_DIRS = frozenset(
    {
        ".git", ".hg", ".svn", "node_modules", "bower_components", "vendor", "third_party",
        ".venv", "venv", "env", ".env", "__pycache__", ".mypy_cache", ".pytest_cache",
        ".ruff_cache", ".tox", ".nox", "dist", "build", "out", ".next", ".nuxt", ".svelte-kit",
        "coverage", ".turbo", ".cache", "site-packages", ".idea", ".vscode", ".gradle",
        "target", "bin", "obj",
    }
)  # fmt: skip

# Never read: credentials, keys and local environment files.
SENSITIVE_PATTERNS = (
    ".env", ".env.*", "*.env", "*.pem", "*.key", "*.p12", "*.pfx", "*.jks", "*.keystore",
    "id_rsa*", "id_ed25519*", "id_ecdsa*", "*.kdbx", ".npmrc", ".pypirc", ".netrc",
    "credentials", "credentials.*", "secrets.*", "*.secret", "*.tfstate", "*.tfvars",
    "service-account*.json", ".htpasswd",
)  # fmt: skip
# Template files are safe to read and often document configuration.
SENSITIVE_EXCEPTIONS = (".env.example", ".env.sample", ".env.template", ".env.dist")

LANGUAGES = {
    ".py": "python", ".pyi": "python",
    ".js": "javascript", ".mjs": "javascript", ".cjs": "javascript", ".jsx": "javascript",
    ".ts": "typescript", ".mts": "typescript", ".cts": "typescript", ".tsx": "tsx",
    ".sql": "sql", ".prisma": "prisma",
    ".java": "java", ".kt": "kotlin", ".kts": "kotlin", ".go": "go", ".rb": "ruby",
    ".php": "php", ".cs": "csharp",
    ".csproj": "dotnet-manifest", ".rake": "ruby", ".rs": "rust",
    ".scala": "scala", ".swift": "swift",
    ".c": "c", ".h": "c", ".cpp": "cpp", ".hpp": "cpp", ".ex": "elixir", ".exs": "elixir",
}  # fmt: skip
MANIFESTS = {
    "package.json": "npm-manifest",
    "pyproject.toml": "python-manifest",
    "setup.cfg": "python-manifest",
    "Pipfile": "python-manifest",
    "pom.xml": "java-manifest",
    "build.gradle": "java-manifest",
    "build.gradle.kts": "java-manifest",
    "go.mod": "go-manifest",
    "Gemfile": "ruby-manifest",
    "composer.json": "php-manifest",
    "packages.config": "dotnet-manifest",
    "Directory.Packages.props": "dotnet-manifest",
}
# Languages with an analyser in this release; others are counted only.
ANALYZED_LANGUAGES = frozenset(
    {"python", "javascript", "typescript", "tsx", "sql", "prisma", "npm-manifest",
     "python-manifest", "python-requirements", "java", "java-manifest", "go", "go-manifest",
     "kotlin", "csharp", "ruby", "php", "ruby-manifest", "php-manifest", "dotnet-manifest"}
)  # fmt: skip


@dataclass(frozen=True)
class InventoryLimits:
    max_files: int = 20_000
    max_file_bytes: int = 1_000_000
    max_total_bytes: int = 300_000_000


@dataclass
class InventoryEntry:
    path: str  # relative, '/'-separated
    absolute: Path
    language: str
    size: int
    sensitive: bool = False


def language_of(name: str, first_line: bytes = b"") -> str | None:
    if name in MANIFESTS:
        return MANIFESTS[name]
    lower = name.lower()
    if lower.startswith("requirements") and lower.endswith((".txt", ".in")):
        return "python-requirements"
    ext = os.path.splitext(lower)[1]
    if ext in LANGUAGES:
        return LANGUAGES[ext]
    if first_line.startswith(b"#!"):
        if b"python" in first_line:
            return "python"
        if b"node" in first_line:
            return "javascript"
    return None


def is_sensitive(name: str) -> bool:
    lower = name.lower()
    if lower in SENSITIVE_EXCEPTIONS:
        return False
    return any(fnmatch.fnmatch(lower, p) for p in SENSITIVE_PATTERNS)


def walk(root: Path, limits: InventoryLimits) -> Iterator[InventoryEntry]:
    """Yield source files under ``root`` (sorted, deterministic). Stops at ``max_files``."""
    count = 0
    stack = [root]
    while stack:
        directory = stack.pop()
        try:
            entries = sorted(os.scandir(directory), key=lambda e: e.name, reverse=True)
        except OSError:
            continue
        subdirs: list[Path] = []
        files: list[os.DirEntry[str]] = []
        for entry in entries:
            try:
                mode = entry.stat(follow_symlinks=False).st_mode
            except OSError:
                continue
            if stat.S_ISLNK(mode):
                continue
            if stat.S_ISDIR(mode):
                if entry.name not in EXCLUDED_DIRS and not entry.name.endswith(".egg-info"):
                    subdirs.append(Path(entry.path))
            elif stat.S_ISREG(mode):
                files.append(entry)
        for entry in reversed(files):
            relative = Path(entry.path).relative_to(root).as_posix()
            size = entry.stat(follow_symlinks=False).st_size
            if is_sensitive(entry.name):
                yield InventoryEntry(relative, Path(entry.path), "sensitive", size, True)
                continue
            language = language_of(
                entry.name, _first_line(Path(entry.path)) if "." not in entry.name else b""
            )
            if language is None:
                continue
            count += 1
            if count > limits.max_files:
                return
            yield InventoryEntry(relative, Path(entry.path), language, size)
        stack.extend(subdirs)


def _first_line(path: Path) -> bytes:
    try:
        with path.open("rb") as fh:
            return fh.readline(200)
    except OSError:
        return b""
