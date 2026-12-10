"""Normalised adapter errors. Native driver information is preserved, never replaced."""

from __future__ import annotations

from typing import Any


class AdapterError(Exception):
    category = "adapter_error"
    retryable = False

    def __init__(
        self,
        message: str,
        *,
        native_code: str | None = None,
        native_class: str | None = None,
        sqlstate: str | None = None,
        retryable: bool | None = None,
        detail: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.native_code = native_code
        self.native_class = native_class
        self.sqlstate = sqlstate
        if retryable is not None:
            self.retryable = retryable
        self.detail = detail or {}

    def to_dict(self) -> dict[str, Any]:
        return {
            "category": self.category,
            "message": self.message,
            "native_code": self.native_code,
            "native_class": self.native_class,
            "sqlstate": self.sqlstate,
            "retryable": self.retryable,
            **({"detail": self.detail} if self.detail else {}),
        }


class ConfigurationError(AdapterError):
    category = "configuration_error"


class PolicyViolation(AdapterError):
    """The platform's safety policy forbids this target (e.g. cloud metadata address)."""

    category = "policy_violation"


class ConnectionFailed(AdapterError):
    category = "connection_failed"
    retryable = True


class TlsError(ConnectionFailed):
    category = "tls_error"
    retryable = False


class AuthenticationFailed(AdapterError):
    category = "authentication_failed"


class PermissionDenied(AdapterError):
    category = "permission_denied"


class TimeoutExceeded(AdapterError):
    category = "timeout"
    retryable = True


class ReadOnlyViolation(AdapterError):
    category = "read_only_violation"


class UnsupportedOperation(AdapterError):
    category = "unsupported_operation"


class QueryError(AdapterError):
    category = "query_error"


class ResourceExhausted(AdapterError):
    category = "resource_exhausted"
    retryable = True


class DriverUnavailable(AdapterError):
    category = "driver_unavailable"
