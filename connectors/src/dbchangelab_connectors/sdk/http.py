"""Sessions over an engine's HTTP API, with the standard library's client.

One connection to one host: redirects are not followed, proxies from the environment are not
used (they would bypass the host policy), and the size of an answer is limited.
"""

from __future__ import annotations

import base64
import http.client
import json
import ssl
from typing import Any, Protocol

from pydantic import SecretStr

from .adapter import Adapter, Session
from .common import TlsMode, tls_context
from .errors import (
    AdapterError,
    AuthenticationFailed,
    ConfigurationError,
    ConnectionFailed,
    PermissionDenied,
    QueryError,
    TimeoutExceeded,
    TlsError,
)
from .policy import AdapterContext
from .types import AccessMode

MAX_RESPONSE_BYTES = 32 * 1024 * 1024


def basic_auth(username: str | None, password: SecretStr | None) -> dict[str, str]:
    if not username:
        return {}
    secret = password.get_secret_value() if password else ""
    return {"Authorization": "Basic " + base64.b64encode(f"{username}:{secret}".encode()).decode()}


class HttpConfig(Protocol):
    host: str
    port: int
    tls_mode: TlsMode
    ca_certificate: str | None
    connect_timeout_s: int
    operation_timeout_s: int


class HttpSession(Session):
    def __init__(
        self, adapter: Adapter, config: Any, mode: AccessMode, context: AdapterContext
    ) -> None:
        super().__init__(adapter, config, mode, context)
        where: HttpConfig = config
        context.host_policy.check(where.host, where.port)
        self._timeout = min(where.operation_timeout_s, context.max_operation_timeout_s)
        self._read_timeout: float = self._timeout
        self._headers = {
            "Accept": "application/json",
            "User-Agent": context.application_name,
            **self._auth_headers(),
        }
        tls = tls_context(where.tls_mode, where.ca_certificate)
        self._encrypted = tls is not None
        self._http: http.client.HTTPConnection = (
            http.client.HTTPSConnection(
                where.host, where.port, timeout=where.connect_timeout_s, context=tls
            )
            if tls
            else http.client.HTTPConnection(where.host, where.port, timeout=where.connect_timeout_s)
        )
        try:
            self._connect()
        except (OSError, UnicodeError) as exc:
            raise self._broken(exc) from None

    def _auth_headers(self) -> dict[str, str]:
        return {}

    def _connect(self) -> None:
        self._http.connect()
        self._http.sock.settimeout(self._read_timeout)

    def _broken(self, exc: Exception) -> AdapterError:
        self._http.close()
        kw: dict[str, Any] = {"native_class": type(exc).__name__}
        if isinstance(exc, ssl.SSLError):
            return TlsError("TLS handshake or certificate verification failed", **kw)
        if isinstance(exc, TimeoutError):
            return TimeoutExceeded("the server did not answer in time", **kw)
        return ConnectionFailed("could not reach the server", **kw)

    def _error_message(self, data: Any) -> str:
        """The server's explanation in an error answer."""
        return str(data.get("message", "")) if isinstance(data, dict) else ""

    def _status_error(self, status: int, data: Any) -> AdapterError:
        kw: dict[str, Any] = {"native_code": str(status)}
        reason = self._error_message(data)
        if status == 401:
            return AuthenticationFailed("authentication failed", **kw)
        if status == 403:
            return PermissionDenied(reason or "not allowed", **kw)
        return QueryError(reason or f"HTTP status {status}", **kw)

    def _send(
        self, method: str, path: str, body: Any = None, headers: dict[str, str] | None = None
    ) -> Any:
        """One request, unguarded. A ``str`` body is sent as it is, anything else as JSON.
        Returns the parsed JSON, or the text of an answer of another type."""
        payload = None
        sent = {**self._headers, **(headers or {})}
        if body is not None:
            payload = (body if isinstance(body, str) else json.dumps(body)).encode()
            sent.setdefault("Content-Type", "application/json")
        try:
            if self._http.sock is None:  # the last answer closed the connection
                self._connect()
            self._http.request(method, path, payload, sent)
            response = self._http.getresponse()
            raw = response.read(MAX_RESPONSE_BYTES + 1)
            self._answer_headers = response.headers
        except (OSError, http.client.HTTPException) as exc:
            raise self._broken(exc) from None
        if len(raw) > MAX_RESPONSE_BYTES:
            self._http.close()
            raise QueryError("the answer is larger than the adapter accepts")
        kind = (response.getheader("Content-Type") or "").partition(";")[0].strip().lower()
        data: Any = None
        try:
            if raw and (kind.endswith("json") or raw[:1] in (b"{", b"[")):
                data = json.loads(raw)
            elif raw:
                data = raw.decode()
        except ValueError:
            if response.status < 300:
                raise ConfigurationError("The server's answer could not be read.") from None
        if response.status >= 300:
            raise self._status_error(response.status, data)
        return data

    def _close(self) -> None:
        self._http.close()
