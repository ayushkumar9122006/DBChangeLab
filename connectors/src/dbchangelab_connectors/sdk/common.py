"""Reusable configuration fields and helpers for network engines."""

from __future__ import annotations

import ssl
from enum import StrEnum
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


class TlsMode(StrEnum):
    DISABLE = "disable"
    REQUIRE = "require"
    VERIFY_FULL = "verify-full"


def tls_mode_field() -> Any:
    return Field(
        TlsMode.VERIFY_FULL,
        title="TLS mode",
        description="verify-full is recommended. 'require' does not verify the server; "
        "'disable' sends the password unencrypted.",
        json_schema_extra=ui("TLS", 10),
    )


def tls_context(mode: TlsMode, ca_certificate: str | None) -> ssl.SSLContext | None:
    if mode is TlsMode.DISABLE:
        return None
    context = ssl.create_default_context(cadata=ca_certificate or None)
    if mode is TlsMode.REQUIRE:
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
    return context
