from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

from app.connections.models import EnvironmentClass

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
AdapterId = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{1,40}$")]
# Bounded, opaque values: secrets are never echoed back in validation errors.
SecretValue = Annotated[str, StringConstraints(max_length=16384)]


def _bounded(value: dict[str, Any]) -> dict[str, Any]:
    if len(value) > 64:
        raise ValueError("too many fields")
    return value


class ConnectionCreate(BaseModel):
    name: Name
    adapter_id: AdapterId
    environment: EnvironmentClass
    config: dict[str, Any] = Field(description="Non-secret configuration (adapter schema).")
    secrets: dict[str, SecretValue] = Field(
        default_factory=dict, description="Secret fields; write-only, never returned."
    )

    @field_validator("config", "secrets")
    @classmethod
    def _limit(cls, value: dict[str, Any]) -> dict[str, Any]:
        return _bounded(value)


class ConnectionUpdate(BaseModel):
    name: Name | None = None
    environment: EnvironmentClass | None = None
    config: dict[str, Any] | None = Field(
        None,
        description="Full replacement of the non-secret configuration. Changing it requires "
        "re-entering every stored secret in the same request.",
    )
    secrets: dict[str, SecretValue | None] | None = Field(
        None, description="Secrets to set (string) or clear (null). Omitted secrets are kept."
    )

    @field_validator("config", "secrets")
    @classmethod
    def _limit(cls, value: dict[str, Any] | None) -> dict[str, Any] | None:
        return _bounded(value) if value is not None else value


class UnsavedConnectionTest(BaseModel):
    adapter_id: AdapterId
    config: dict[str, Any]
    secrets: dict[str, SecretValue] = Field(default_factory=dict)

    @field_validator("config", "secrets")
    @classmethod
    def _limit(cls, value: dict[str, Any]) -> dict[str, Any]:
        return _bounded(value)


class ConnectionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    org_id: uuid.UUID
    project_id: uuid.UUID
    name: str
    adapter_id: str
    environment: EnvironmentClass
    config: dict[str, Any]
    secret_fields: list[str] = Field(description="Names of secrets that are set (never values).")
    last_tested_at: datetime | None
    last_test_ok: bool | None
    last_test_result: dict[str, Any] | None
    created_at: datetime
    updated_at: datetime


class CapabilityOut(BaseModel):
    key: str
    title: str
    description: str
    kind: str
    planned_phase: int | None
    level: str
    limitations: list[str]
    conditions: list[dict[str, str]]
    verified_on: list[str] = Field(
        default_factory=list,
        description="Engine versions on which conformance tests confirmed the declared level "
        "(adapter catalogue only; empty means not proven by the suite).",
    )


class AdapterOut(BaseModel):
    id: str
    status: str
    unavailable_reason: str | None
    display_name: str | None
    family: str | None
    engine: str | None
    description: str | None
    documentation_url: str | None
    query_languages: list[str]
    driver: dict[str, Any] | None
    config_schema: dict[str, Any] | None
    secret_fields: list[str]
    capabilities: list[CapabilityOut]
    verified_versions: list[str] = Field(
        description="Engine versions on which the conformance suite passed for this release."
    )
    enabled: bool = Field(description="False when platform policy disables the adapter.")
    disabled_reason: str | None = None


class AdapterList(BaseModel):
    sdk_version: str
    items: list[AdapterOut]


class ConnectionTestOut(BaseModel):
    ok: bool
    adapter_id: str
    duration_ms: float
    server: dict[str, Any] | None = None
    health: dict[str, Any] | None = None
    permissions: dict[str, Any] | None = None
    capabilities: list[CapabilityOut] | None = None
    error: dict[str, Any] | None = None
    warnings: list[str] = Field(default_factory=list)
