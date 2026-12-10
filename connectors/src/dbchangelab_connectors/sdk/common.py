"""Reusable configuration fields and helpers for network engines."""

from __future__ import annotations

from typing import Annotated, Any

from pydantic import AfterValidator, Field

from dbchangelab_connectors.sdk.config import ui


def _no_scheme(value: str) -> str:
    if "://" in value or "/" in value or "@" in value or any(c.isspace() for c in value):
        raise ValueError("enter a host name or IP address only (no URL, path or credentials)")
    return value


Host = Annotated[
    str,
    Field(min_length=1, max_length=253, title="Host", json_schema_extra=ui("Connection", 10)),
    AfterValidator(_no_scheme),
]


def port_field(default: int) -> Any:
    return Field(default, ge=1, le=65535, title="Port", json_schema_extra=ui("Connection", 20))


PEM_HINT = ui("TLS", 30, **{"x-ui-widget": "textarea"})


def pem_field(title: str = "CA certificate (PEM)") -> Any:
    return Field(
        None,
        max_length=65536,
        title=title,
        description="PEM-encoded CA certificate used to verify the server.",
        json_schema_extra=PEM_HINT,
    )


def validate_pem(value: str | None) -> str | None:
    if value is not None and "-----BEGIN CERTIFICATE-----" not in value:
        raise ValueError("must be a PEM-encoded certificate")
    return value


Pem = Annotated[str | None, AfterValidator(validate_pem)]
