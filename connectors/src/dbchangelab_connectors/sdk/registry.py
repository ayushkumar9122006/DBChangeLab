"""Adapter discovery and validation.

Adapters register under the ``dbchangelab.adapters`` entry-point group. Each is
loaded and validated independently: an import error, a missing driver or an
invalid declaration marks only that adapter ``unavailable`` (with the reason),
never the registry or the platform.
"""

from __future__ import annotations

import importlib.metadata as md
from dataclasses import dataclass
from typing import Literal

from dbchangelab_connectors import SDK_VERSION
from dbchangelab_connectors.sdk.adapter import Adapter
from dbchangelab_connectors.sdk.capabilities import CAPABILITY_CATALOG, CapabilityLevel

ENTRY_POINT_GROUP = "dbchangelab.adapters"


@dataclass(frozen=True)
class Registration:
    id: str
    status: Literal["available", "unavailable"]
    adapter: Adapter | None
    reason: str | None = None
    sdk_version: str = SDK_VERSION


def validate_adapter(entry_name: str, adapter: Adapter) -> None:
    info = adapter.info
    if info.id != entry_name:
        raise ValueError(f"adapter id '{info.id}' does not match entry point '{entry_name}'")
    declared = adapter.declared_capabilities.capabilities
    missing = set(CAPABILITY_CATALOG) - set(declared)
    if missing:
        raise ValueError(f"capabilities not declared: {sorted(missing)}")
    for key, status in declared.items():
        definition = CAPABILITY_CATALOG[key]
        if (
            definition.planned_phase is not None
            and status.level in (CapabilityLevel.SUPPORTED, CapabilityLevel.PARTIAL)
            and key not in IMPLEMENTED_FEATURES
        ):
            raise ValueError(f"'{key}' is declared but the SDK has no implementation for it yet")
    secret_names = adapter.config_model.secret_field_names()
    schema = adapter.config_model.form_schema()
    for name in secret_names:
        prop = schema["properties"][name]
        if not any(b.get("writeOnly") for b in [prop, *prop.get("anyOf", [])]):
            raise ValueError(f"secret field '{name}' is not marked writeOnly in the schema")


# Feature capabilities that exist in the SDK today. Planned features cannot be declared
# (the registry refuses), so the UI can never offer something that does not exist.
IMPLEMENTED_FEATURES: frozenset[str] = frozenset(
    {
        "contracts.execute",
        "workload.capture",
        "plan.explain",
        "index.analysis",
        "experiment.isolation",
        "failure.injection",
    }
)


class AdapterRegistry:
    def __init__(self, registrations: dict[str, Registration]) -> None:
        self._registrations = registrations

    @classmethod
    def discover(cls) -> AdapterRegistry:
        regs: dict[str, Registration] = {}
        for ep in md.entry_points(group=ENTRY_POINT_GROUP):
            regs[ep.name] = cls._load(ep)
        return cls(regs)

    @classmethod
    def from_adapters(cls, adapters: dict[str, type[Adapter]]) -> AdapterRegistry:
        regs = {}
        for name, adapter_cls in adapters.items():
            try:
                adapter = adapter_cls()
                validate_adapter(name, adapter)
                regs[name] = Registration(name, "available", adapter)
            except Exception as exc:
                regs[name] = Registration(name, "unavailable", None, f"{type(exc).__name__}: {exc}")
        return cls(regs)

    @staticmethod
    def _load(ep: md.EntryPoint) -> Registration:
        try:
            adapter_cls = ep.load()
            adapter = adapter_cls()
            validate_adapter(ep.name, adapter)
            return Registration(ep.name, "available", adapter)
        except ModuleNotFoundError as exc:
            return Registration(ep.name, "unavailable", None, f"driver not installed: {exc.name}")
        except Exception as exc:
            return Registration(ep.name, "unavailable", None, f"{type(exc).__name__}: {exc}")

    def all(self) -> list[Registration]:
        return sorted(self._registrations.values(), key=lambda r: r.id)

    def get(self, adapter_id: str) -> Registration | None:
        return self._registrations.get(adapter_id)

    def available(self, adapter_id: str) -> Adapter | None:
        reg = self._registrations.get(adapter_id)
        return reg.adapter if reg and reg.status == "available" else None
