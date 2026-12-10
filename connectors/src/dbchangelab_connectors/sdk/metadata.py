"""Universal metadata model, canonicalisation and fingerprints.

A snapshot is a flat list of :class:`SchemaObject`. Each object keeps the engine's own
vocabulary (``kind`` is native: ``table``, ``materialized_view``, ``collection``,
``key_pattern`` ...) and its attributes in three sections:

* ``definition`` - structural attributes; the only section that is fingerprinted;
* ``details`` - descriptive attributes that are not structure (owner, tablespace,
  comment-like engine metadata); compared by the diff but not fingerprinted;
* ``statistics`` - volatile measurements (row estimates, sizes, memory usage, sampled
  distributions); never fingerprinted and never compared.

Objects whose existence is *inferred* from sampled data (MongoDB document fields, Redis
key patterns) carry ``origin="inferred"``: they are shown and compared, clearly marked,
but they never contribute to the fingerprint, because sampling is not deterministic.

Nothing here assumes tables, columns or SQL.
"""

from __future__ import annotations

import base64
import datetime as dt
import decimal
import hashlib
import json
import math
import time
import uuid
from collections.abc import Callable, Iterable, Mapping
from enum import StrEnum
from typing import Any
from urllib.parse import quote, unquote

from pydantic import BaseModel, Field

from dbchangelab_connectors.sdk.errors import AdapterError
from dbchangelab_connectors.sdk.types import ServerInfo

FORMAT_VERSION = 1
FINGERPRINT_ALGORITHM = "sha256/dbcl-canonical-v1"
DEFAULT_MAX_OBJECTS = 200_000
MAX_TEXT_LENGTH = 100_000


class ObjectOrigin(StrEnum):
    CATALOG = "catalog"
    INFERRED = "inferred"


class DiscoveryCancelled(AdapterError):
    category = "cancelled"


class DiscoveryOptions(BaseModel):
    """Options understood by every adapter. Adapters ignore options that do not apply to
    their engine and record what they applied in the snapshot."""

    namespaces: list[str] | None = Field(
        None,
        max_length=500,
        description="Restrict discovery to these namespaces (PostgreSQL schemas, MySQL and "
        "MongoDB databases, Redis logical databases). Default: all non-system namespaces.",
    )
    include_system: bool = Field(False, description="Also discover system namespaces.")
    include_statistics: bool = Field(True, description="Collect volatile statistics.")
    include_source: bool = Field(
        True, description="Keep view/routine/trigger source text (truncated when very long)."
    )
    sample_documents: int = Field(
        100,
        ge=0,
        le=1000,
        description="Documents sampled per collection to infer structure (document "
        "engines). Only field paths and types are kept, never values. 0 disables sampling.",
    )
    sample_keys: int = Field(
        1000,
        ge=0,
        le=20000,
        description="Keys scanned per logical database to infer key patterns (key-value "
        "engines). Only generalised patterns are kept, never key names or values.",
    )
    max_objects: int = Field(DEFAULT_MAX_OBJECTS, ge=100, le=1_000_000)

    def wants_namespace(self, name: str, *, system: bool) -> bool:
        if system and not self.include_system:
            return False
        return self.namespaces is None or name in self.namespaces


class SchemaObject(BaseModel):
    kind: str = Field(min_length=1, max_length=64)
    path: list[str] = Field(min_length=1, description="Names from the outermost container.")
    parent_key: str | None = None
    origin: ObjectOrigin = ObjectOrigin.CATALOG
    definition: dict[str, Any] = Field(default_factory=dict)
    details: dict[str, Any] = Field(default_factory=dict)
    statistics: dict[str, Any] = Field(default_factory=dict)

    @property
    def key(self) -> str:
        return object_key(self.kind, self.path)

    @property
    def name(self) -> str:
        return self.path[-1]

    def fingerprint(self) -> str:
        return sha256_hex({"kind": self.kind, "path": self.path, "definition": self.definition})


def object_key(kind: str, path: Iterable[str]) -> str:
    """Stable identity: ``kind:seg/seg/seg`` with each segment percent-encoded, so names
    containing ``/`` or ``:`` cannot collide."""
    return kind + ":" + "/".join(quote(p, safe="") for p in path)


def split_key(key: str) -> tuple[str, list[str]]:
    kind, _, rest = key.partition(":")
    return kind, [unquote(p) for p in rest.split("/")] if rest else []


# --- canonical JSON ----------------------------------------------------------------


def to_json_value(value: Any) -> Any:
    """Convert driver values to deterministic JSON values. Integral floats become ints,
    non-finite floats and decimals become text, bytes become base64."""
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        if math.isfinite(value):
            return int(value) if value.is_integer() else value
        return str(value)
    if isinstance(value, decimal.Decimal):
        return str(value)
    if isinstance(value, (bytes, bytearray, memoryview)):
        return {"$base64": base64.b64encode(bytes(value)).decode()}
    if isinstance(value, (dt.datetime, dt.date, dt.time)):
        return value.isoformat()
    if isinstance(value, dt.timedelta):
        return value.total_seconds()
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, StrEnum):
        return value.value
    if isinstance(value, Mapping):
        return {str(k): to_json_value(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [to_json_value(v) for v in value]
    if isinstance(value, (set, frozenset)):
        return sorted((to_json_value(v) for v in value), key=canonical_json)
    return str(value)


def canonical_json(value: Any) -> str:
    return json.dumps(
        to_json_value(value), sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )


def sha256_hex(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode()).hexdigest()


def clip_text(text: str | None) -> tuple[str | None, dict[str, Any]]:
    """Return ``(text, extra)``: long source text is truncated and its full hash kept so
    changes are still detected."""
    if text is None or len(text) <= MAX_TEXT_LENGTH:
        return text, {}
    digest = hashlib.sha256(text.encode()).hexdigest()
    return text[:MAX_TEXT_LENGTH], {"source_truncated": True, "source_sha256": digest}


def schema_fingerprint(adapter_id: str, objects: Iterable[SchemaObject]) -> str:
    """Fingerprint of the catalog structure. Independent of object order, server version,
    statistics, details and inferred objects."""
    entries = sorted((o.key, o.fingerprint()) for o in objects if o.origin is ObjectOrigin.CATALOG)
    h = hashlib.sha256()
    h.update(canonical_json({"algorithm": FINGERPRINT_ALGORITHM, "adapter": adapter_id}).encode())
    for key, fp in entries:
        h.update(b"\n")
        h.update(key.encode())
        h.update(b"\x00")
        h.update(fp.encode())
    return h.hexdigest()


# --- discovery runtime -------------------------------------------------------------


class DiscoveryMonitor:
    """Progress and cancellation channel between the platform and a running discovery.
    Adapters call :meth:`step` between units of work; it raises when cancelled."""

    def __init__(
        self,
        *,
        on_progress: Callable[[float, str], None] | None = None,
        is_cancelled: Callable[[], bool] | None = None,
        deadline_s: float | None = None,
    ) -> None:
        self._on_progress = on_progress
        self._is_cancelled = is_cancelled
        self._deadline = time.monotonic() + deadline_s if deadline_s else None

    def step(self, fraction: float, message: str) -> None:
        if self._is_cancelled and self._is_cancelled():
            raise DiscoveryCancelled("discovery was cancelled")
        if self._deadline is not None and time.monotonic() > self._deadline:
            from dbchangelab_connectors.sdk.errors import TimeoutExceeded

            raise TimeoutExceeded("discovery exceeded its time limit", retryable=False)
        if self._on_progress:
            self._on_progress(max(0.0, min(1.0, fraction)), message)


class ObjectLimitReached(Exception):
    pass


class SnapshotBuilder:
    def __init__(self, options: DiscoveryOptions) -> None:
        self.options = options
        self.objects: list[SchemaObject] = []
        self._keys: set[str] = set()
        self.warnings: list[str] = []
        self.limitations: list[str] = []
        self.complete = True
        self.scope: dict[str, Any] = {}

    def add(
        self,
        kind: str,
        path: Iterable[str],
        *,
        parent: SchemaObject | None = None,
        definition: Mapping[str, Any] | None = None,
        details: Mapping[str, Any] | None = None,
        statistics: Mapping[str, Any] | None = None,
        origin: ObjectOrigin = ObjectOrigin.CATALOG,
    ) -> SchemaObject:
        if len(self.objects) >= self.options.max_objects:
            if self.complete:
                self.complete = False
                self.warnings.append(
                    f"Discovery stopped at the object limit ({self.options.max_objects}); "
                    "the snapshot is incomplete."
                )
            raise ObjectLimitReached
        obj = SchemaObject(
            kind=kind,
            path=[str(p) for p in path],
            parent_key=parent.key if parent else None,
            origin=origin,
            definition=to_json_value(dict(definition or {})),
            details=to_json_value({k: v for k, v in (details or {}).items() if v is not None}),
            statistics=(
                to_json_value({k: v for k, v in (statistics or {}).items() if v is not None})
                if self.options.include_statistics
                else {}
            ),
        )
        if obj.key in self._keys:
            # Engines can expose the same identity twice (e.g. MySQL case folding);
            # keep the first and say so rather than produce an ambiguous snapshot.
            self.warnings.append(f"Duplicate object identity ignored: {obj.key}")
            return obj
        self._keys.add(obj.key)
        self.objects.append(obj)
        return obj

    def limitation(self, text: str) -> None:
        if text not in self.limitations:
            self.limitations.append(text)

    def warn(self, text: str) -> None:
        if text not in self.warnings:
            self.warnings.append(text)


class Snapshot(BaseModel):
    format_version: int = FORMAT_VERSION
    fingerprint_algorithm: str = FINGERPRINT_ALGORITHM
    adapter_id: str
    adapter_version: str
    sdk_version: str
    engine: str
    server: ServerInfo
    scope: dict[str, Any] = Field(
        default_factory=dict, description="What was inspected, e.g. the database name."
    )
    options: DiscoveryOptions
    canonicalization: list[str] = Field(
        default_factory=list, description="Engine-specific canonicalisation rules applied."
    )
    started_at: dt.datetime
    duration_ms: float
    complete: bool
    warnings: list[str] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)
    fingerprint: str
    objects: list[SchemaObject]

    def kinds(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for o in self.objects:
            counts[o.kind] = counts.get(o.kind, 0) + 1
        return dict(sorted(counts.items()))

    def recompute_fingerprint(self) -> str:
        return schema_fingerprint(self.adapter_id, self.objects)
