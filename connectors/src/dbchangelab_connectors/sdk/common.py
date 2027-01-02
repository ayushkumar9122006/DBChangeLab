"""Reusable configuration fields and helpers for network engines."""

from __future__ import annotations

import ssl
from enum import StrEnum
from typing import Annotated, Any

from pydantic import AfterValidator, Field, model_validator

from dbchangelab_connectors.sdk.config import ConnectionConfig, SecretField, ui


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


class ClientCertificateFields(ConnectionConfig):
    """For servers that ask the client for a certificate (mutual TLS)."""

    client_certificate: Pem = Field(
        None,
        max_length=65536,
        title="Client certificate (PEM)",
        description="Only for servers that ask for one, with any intermediate certificates.",
        json_schema_extra=ui("TLS", 40, **{"x-ui-widget": "textarea"}),
    )
    client_key: SecretField | None = Field(
        None,
        max_length=65536,
        title="Client key (PEM)",
        description="The certificate's private key, without a passphrase.",
        json_schema_extra=ui("TLS", 50, **{"x-ui-widget": "textarea"}),
    )

    @model_validator(mode="after")
    def _certificate_and_key(self) -> ClientCertificateFields:
        if (self.client_certificate is None) != (self.client_key is None):
            raise ValueError("a client certificate and its key are needed together")
        if self.client_key and "PRIVATE KEY-----" not in self.client_key.get_secret_value():
            raise ValueError("the client key must be in PEM form")
        return self

    def client_pem(self) -> tuple[str, str] | None:
        """(certificate, key), each ending in a newline."""
        if self.client_certificate is None or self.client_key is None:
            return None
        key = self.client_key.get_secret_value()
        return self.client_certificate.strip() + "\n", key.strip() + "\n"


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
