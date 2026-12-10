"""Connection configuration models.

Each adapter defines a Pydantic model; its JSON Schema drives the dynamically
generated connection form in the frontend. Secret fields are marked
``x-secret``/``writeOnly``: the platform splits them off on save, encrypts them,
and never returns them through the API.
"""

from __future__ import annotations

from typing import Annotated, Any, ClassVar

from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError, WithJsonSchema

from dbchangelab_connectors.sdk.errors import ConfigurationError

SecretField = Annotated[
    SecretStr,
    WithJsonSchema({"type": "string", "format": "password", "writeOnly": True, "x-secret": True}),
]


def ui(group: str, order: int, **extra: Any) -> dict[str, Any]:
    """UI hints for the form renderer."""
    return {"x-ui-group": group, "x-ui-order": order, **extra}


class ConnectionConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    # Groups shown in the form, in order.
    ui_groups: ClassVar[list[str]] = ["Connection", "Authentication", "TLS", "Advanced"]

    connect_timeout_s: int = Field(
        10, ge=1, le=60, title="Connect timeout (s)", json_schema_extra=ui("Advanced", 90)
    )

    @classmethod
    def secret_field_names(cls) -> set[str]:
        """Fields whose schema (directly or in an ``anyOf`` branch) is marked x-secret."""
        props = cls.model_json_schema(mode="validation").get("properties", {})
        names = set()
        for name, prop in props.items():
            branches = [prop, *prop.get("anyOf", [])]
            if any(b.get("x-secret") for b in branches):
                names.add(name)
        return names

    @classmethod
    def form_schema(cls) -> dict[str, Any]:
        schema = cls.model_json_schema(mode="validation")
        schema["x-ui-groups"] = cls.ui_groups
        return schema

    @classmethod
    def from_parts(cls, public: dict[str, Any], secrets: dict[str, str | None]) -> ConnectionConfig:
        secret_names = cls.secret_field_names()
        leaked = secret_names & public.keys()
        if leaked:
            raise ConfigurationError(f"secret fields must not be stored as plain config: {leaked}")
        unknown = set(secrets) - secret_names
        if unknown:
            raise ConfigurationError(f"unknown secret fields: {sorted(unknown)}")
        merged = {**public, **{k: v for k, v in secrets.items() if v is not None}}
        try:
            return cls.model_validate(merged)
        except ValidationError as exc:
            # Messages only: never echo input values (they may be secrets).
            details = "; ".join(
                f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in exc.errors()
            )
            raise ConfigurationError(f"invalid configuration: {details}") from None

    def split(self) -> tuple[dict[str, Any], dict[str, str]]:
        """(public config, secrets) — secrets only for fields that are set."""
        secret_names = self.secret_field_names()
        public = self.model_dump(mode="json", exclude=secret_names)
        secrets = {}
        for name in secret_names:
            value = getattr(self, name)
            if value is not None:
                secrets[name] = value.get_secret_value()
        return public, secrets

    def secret_values(self) -> list[str]:
        return list(self.split()[1].values())
