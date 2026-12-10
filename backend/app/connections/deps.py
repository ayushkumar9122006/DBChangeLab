"""Dependencies for connection endpoints."""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends, Request

from app.connections.runner import ConnectorRuntime
from app.organizations.deps import require_permission_detached
from app.vault.service import Vault


def get_runtime(request: Request) -> ConnectorRuntime:
    runtime: ConnectorRuntime = request.app.state.connector_runtime
    return runtime


def get_vault(request: Request) -> Vault:
    vault: Vault = request.app.state.vault
    return vault


RuntimeDep = Annotated[ConnectorRuntime, Depends(get_runtime)]
VaultDep = Annotated[Vault, Depends(get_vault)]


__all__ = ["RuntimeDep", "VaultDep", "get_runtime", "get_vault", "require_permission_detached"]
