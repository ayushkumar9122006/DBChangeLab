"""Capability model.

Capabilities are granular and engine-specific. Three layers exist:

* **declared** - what the adapter implements (static, in code);
* **proven** - which declared capabilities passed the conformance suite on which
  engine versions (recorded as evidence, see ``conformance``);
* **effective** - what is available on one particular connection (version,
  privileges, extensions), computed by ``Session.probe_capabilities``.

The effective level can never exceed the declared level.
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, Field


class CapabilityLevel(StrEnum):
    SUPPORTED = "supported"
    PARTIAL = "partial"
    UNSUPPORTED = "unsupported"
    UNKNOWN = "unknown"


_RANK = {
    CapabilityLevel.UNSUPPORTED: 0,
    CapabilityLevel.UNKNOWN: 1,
    CapabilityLevel.PARTIAL: 2,
    CapabilityLevel.SUPPORTED: 3,
}


class CapabilityDefinition(BaseModel):
    key: str
    title: str
    description: str
    kind: str = Field(
        description="'feature' (DBChangeLab functionality) or 'engine' (engine trait)"
    )
    planned_phase: int | None = Field(None, description="Roadmap phase for not-yet-built features")


def _d(
    key: str, title: str, description: str, kind: str = "feature", phase: int | None = None
) -> CapabilityDefinition:
    return CapabilityDefinition(
        key=key, title=title, description=description, kind=kind, planned_phase=phase
    )


CAPABILITY_CATALOG: dict[str, CapabilityDefinition] = {
    d.key: d
    for d in [
        _d(
            "connection.basic",
            "Connect and authenticate",
            "Establish an authenticated connection with the engine's native driver.",
        ),
        _d("connection.tls", "TLS", "Encrypted connections with certificate verification."),
        _d(
            "connection.timeouts",
            "Timeouts",
            "Connect and operation timeouts enforced by the driver or server.",
        ),
        _d(
            "connection.read_only_session",
            "Server-enforced read-only session",
            "The engine itself rejects writes for DBChangeLab's session, regardless of the "
            "adapter.",
        ),
        _d(
            "connection.read_only_guard",
            "Adapter read-only guard",
            "The adapter refuses write operations before they reach the engine.",
        ),
        _d("server.version", "Version detection", "Detect engine, version and flavour."),
        _d("server.health", "Health check", "Round-trip health check with latency."),
        _d(
            "permissions.probe",
            "Permission detection",
            "Report what the connected account can do and what DBChangeLab features need.",
        ),
        _d(
            "query.read",
            "Bounded read queries",
            "Run read-only queries/commands with row and time limits.",
        ),
        _d("connection.ssh_tunnel", "SSH tunnel", "Connect through an SSH bastion.", phase=17),
        _d(
            "connection.cloud_auth",
            "Cloud IAM authentication",
            "AWS/GCP/Azure identity-based authentication.",
            phase=16,
        ),
        _d(
            "metadata.discovery",
            "Metadata discovery",
            "Discover the engine's native objects (tables, collections, key patterns ...) "
            "with their engine-specific attributes.",
        ),
        _d(
            "metadata.sampling",
            "Structure sampling",
            "Infer structure from a bounded sample of data (document fields, key patterns). "
            "Only shapes are kept, never values; results are marked as inferred.",
        ),
        _d(
            "schema.snapshot",
            "Schema snapshots",
            "Capture versioned, reproducible snapshots of the discovered metadata.",
        ),
        _d(
            "schema.fingerprint",
            "Schema fingerprints",
            "Deterministic fingerprint of the catalog structure using engine-specific "
            "canonicalisation.",
        ),
        _d("schema.diff", "Schema diff", "Compare two snapshots object by object."),
        _d(
            "change.parse",
            "Migration analysis",
            "Read migrations for this engine into change operations and analyse them statically.",
        ),
        _d(
            "contracts.execute",
            "Data contracts",
            "Run declarative data contracts as read-only queries.",
        ),
        _d("workload.capture", "Workload capture", "Read workload statistics.", phase=9),
        _d("plan.explain", "Query plans", "Native explain plans.", phase=9),
        _d("index.analysis", "Index analysis", "Index usage and redundancy.", phase=9),
        _d("experiment.isolation", "Isolated experiments", "Run experiments safely.", phase=10),
        _d("failure.injection", "Failure rehearsal", "Controlled failure scenarios.", phase=11),
        _d(
            "engine.transactions",
            "Transactions",
            "The engine supports multi-operation transactions with rollback.",
            kind="engine",
        ),
        _d(
            "engine.transactional_ddl",
            "Transactional DDL",
            "Schema changes can be rolled back inside a transaction.",
            kind="engine",
        ),
    ]
}


class Condition(BaseModel):
    kind: str = Field(
        description="min_version | privilege | extension | edition | topology | configuration"
    )
    value: str
    description: str


class CapabilityStatus(BaseModel):
    key: str
    level: CapabilityLevel
    conditions: list[Condition] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)


def cap(
    key: str, level: CapabilityLevel, *limitations: str, conditions: list[Condition] | None = None
) -> CapabilityStatus:
    if key not in CAPABILITY_CATALOG:
        raise KeyError(f"unknown capability key: {key}")
    return CapabilityStatus(
        key=key, level=level, limitations=list(limitations), conditions=conditions or []
    )


S, P, U, K = (
    CapabilityLevel.SUPPORTED,
    CapabilityLevel.PARTIAL,
    CapabilityLevel.UNSUPPORTED,
    CapabilityLevel.UNKNOWN,
)


class CapabilityProfile(BaseModel):
    capabilities: dict[str, CapabilityStatus]

    @classmethod
    def build(cls, *statuses: CapabilityStatus) -> CapabilityProfile:
        """Profile covering the whole catalog. Keys not given are unsupported; planned
        features say which phase delivers them."""
        given = {s.key: s for s in statuses}
        caps: dict[str, CapabilityStatus] = {}
        for key, definition in CAPABILITY_CATALOG.items():
            if key in given:
                caps[key] = given[key]
            else:
                note = (
                    f"Not implemented yet (planned for roadmap phase {definition.planned_phase})."
                    if definition.planned_phase
                    else "Not supported by this adapter."
                )
                caps[key] = cap(key, U, note)
        return cls(capabilities=caps)

    def level(self, key: str) -> CapabilityLevel:
        return self.capabilities[key].level

    def with_override(self, status: CapabilityStatus) -> CapabilityProfile:
        """Return a copy with ``status`` applied, never raising a level above this profile."""
        current = self.capabilities[status.key]
        if _RANK[status.level] > _RANK[current.level]:
            status = status.model_copy(update={"level": current.level})
        caps = dict(self.capabilities)
        caps[status.key] = status
        return CapabilityProfile(capabilities=caps)

    def never_exceeds(self, declared: CapabilityProfile) -> bool:
        return all(
            _RANK[s.level] <= _RANK[declared.capabilities[k].level]
            for k, s in self.capabilities.items()
        )
