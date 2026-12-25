"""Import every ORM model so metadata is complete (used by Alembic and tests)."""

from importlib import import_module

MODEL_MODULES = (
    "app.auth.models",
    "app.organizations.models",
    "app.projects.models",
    "app.audit.models",
    "app.vault.models",
    "app.connections.models",
    "app.jobs.models",
    "app.snapshots.models",
    "app.source.models",
    "app.graph.models",
    "app.changes.models",
    "app.compatibility.models",
    "app.contracts.models",
    "app.workload.models",
    "app.experiments.models",
    "app.risk.models",
    "app.verification.models",
    "app.passports.models",
)


def load_all_models() -> None:
    for module in MODEL_MODULES:
        import_module(module)
