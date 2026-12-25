"""Role-based access control: roles, permissions and the role → permission mapping.

Permissions are the unit of authorization checked by the backend. Roles are
bundles of permissions. New permissions are added as features land; a role never
implicitly gains access to a feature that is not listed here.
"""

from __future__ import annotations

from enum import StrEnum


class Role(StrEnum):
    OWNER = "owner"
    ADMIN = "admin"
    MAINTAINER = "maintainer"
    ANALYST = "analyst"
    VIEWER = "viewer"


class Permission(StrEnum):
    ORG_READ = "org.read"
    ORG_UPDATE = "org.update"
    MEMBERS_READ = "members.read"
    MEMBERS_MANAGE = "members.manage"
    PROJECT_READ = "project.read"
    PROJECT_CREATE = "project.create"
    PROJECT_UPDATE = "project.update"
    PROJECT_DELETE = "project.delete"
    AUDIT_READ = "audit.read"
    CONNECTION_READ = "connection.read"
    CONNECTION_TEST = "connection.test"
    CONNECTION_MANAGE = "connection.manage"
    # Creating or changing connections classified as production.
    CONNECTION_MANAGE_PRODUCTION = "connection.manage_production"
    # Capture schema snapshots (reads metadata from the connected database).
    SCHEMA_SNAPSHOT = "schema.snapshot"
    # Delete stored snapshots.
    SCHEMA_DELETE = "schema.delete"
    # Read repositories and source scan results (code facts, paths, line numbers).
    SOURCE_READ = "source.read"
    # Start source scans of registered repositories.
    SOURCE_SCAN = "source.scan"
    # Register, change and remove repositories in a project.
    REPOSITORY_MANAGE = "repository.manage"
    # Link and unlink GitHub App installations for the organization.
    GITHUB_MANAGE = "github.manage"
    # Read dependency graphs, evidence and blast radius (combines source and schema data).
    GRAPH_READ = "graph.read"
    # Build a dependency graph from the latest scans and snapshots.
    GRAPH_BUILD = "graph.build"
    # Read discovered migrations and stored change impact analyses.
    CHANGE_READ = "change.read"
    # Run a change impact analysis (static; no database is contacted).
    CHANGE_ANALYZE = "change.analyze"
    # Read data contracts, their history and run results (including redacted samples).
    CONTRACT_READ = "contract.read"
    # Define, revise and archive data contracts.
    CONTRACT_WRITE = "contract.write"
    # Run contracts read-only against a connection (production needs an admin).
    CONTRACT_RUN = "contract.run"
    # Read workload captures (normalised statements and statistics) and their analysis.
    WORKLOAD_READ = "workload.read"
    # Capture workload statistics and explain queries (production needs an admin).
    WORKLOAD_CAPTURE = "workload.capture"
    # Read experiments, their measurements and reports.
    EXPERIMENT_READ = "experiment.read"
    # Read post-deployment verifications.
    VERIFICATION_READ = "verification.read"
    # Read and export change passports.
    PASSPORT_READ = "passport.read"
    # Seal the evidence about a change into a passport.
    PASSPORT_CREATE = "passport.create"
    # Read rule-based explanations of the evidence.
    ASSISTANT_USE = "assistant.use"
    # Send a question to the AI provider, which costs money.
    ASSISTANT_ASK = "assistant.ask"
    # Approve an assessed change and verify its deployment.
    VERIFICATION_MANAGE = "verification.manage"
    # Authorise and run experiments on disposable copies of development or test databases.
    EXPERIMENT_RUN = "experiment.run"


_VIEWER = frozenset(
    {
        Permission.ORG_READ,
        Permission.MEMBERS_READ,
        Permission.PROJECT_READ,
        Permission.CONNECTION_READ,
        Permission.SOURCE_READ,
        Permission.GRAPH_READ,
        Permission.CHANGE_READ,
        Permission.CONTRACT_READ,
        Permission.WORKLOAD_READ,
        Permission.EXPERIMENT_READ,
        Permission.VERIFICATION_READ,
        Permission.PASSPORT_READ,
        Permission.ASSISTANT_USE,
    }
)
_ANALYST = _VIEWER | {
    Permission.CONNECTION_TEST,
    Permission.SCHEMA_SNAPSHOT,
    Permission.SOURCE_SCAN,
    Permission.GRAPH_BUILD,
    Permission.CHANGE_ANALYZE,
    Permission.PASSPORT_CREATE,
    Permission.ASSISTANT_ASK,
    Permission.CONTRACT_WRITE,
    Permission.CONTRACT_RUN,
    Permission.WORKLOAD_CAPTURE,
}
_MAINTAINER = _ANALYST | {
    Permission.EXPERIMENT_RUN,
    Permission.VERIFICATION_MANAGE,
    Permission.PROJECT_CREATE,
    Permission.PROJECT_UPDATE,
    Permission.CONNECTION_MANAGE,
    Permission.SCHEMA_DELETE,
    Permission.REPOSITORY_MANAGE,
}
_ADMIN = _MAINTAINER | {
    Permission.GITHUB_MANAGE,
    Permission.CONNECTION_MANAGE_PRODUCTION,
    Permission.PROJECT_DELETE,
    Permission.MEMBERS_MANAGE,
    Permission.ORG_UPDATE,
    Permission.AUDIT_READ,
}
_OWNER = _ADMIN

ROLE_PERMISSIONS: dict[Role, frozenset[Permission]] = {
    Role.VIEWER: _VIEWER,
    Role.ANALYST: frozenset(_ANALYST),
    Role.MAINTAINER: frozenset(_MAINTAINER),
    Role.ADMIN: frozenset(_ADMIN),
    Role.OWNER: frozenset(_OWNER),
}

ROLE_RANK: dict[Role, int] = {
    Role.VIEWER: 0,
    Role.ANALYST: 1,
    Role.MAINTAINER: 2,
    Role.ADMIN: 3,
    Role.OWNER: 4,
}


def has_permission(role: Role, permission: Permission) -> bool:
    return permission in ROLE_PERMISSIONS[role]
