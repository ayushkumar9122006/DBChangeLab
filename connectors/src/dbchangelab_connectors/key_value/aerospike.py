"""Aerospike adapter over the server's text "info" protocol, with a plain socket.

Only a fixed list of commands is sent; all of them read. Records are never read. The Community
edition has neither accounts nor TLS (both need Enterprise), so neither is offered.
"""

from __future__ import annotations

import socket
import struct
from typing import Any

from pydantic import Field

from dbchangelab_connectors.key_value.aerospike_discovery import (
    CANONICALIZATION,
    discover_aerospike,
)
from dbchangelab_connectors.sdk.adapter import Adapter, Session
from dbchangelab_connectors.sdk.capabilities import CapabilityProfile, P, S, U, cap
from dbchangelab_connectors.sdk.common import Host, port_field
from dbchangelab_connectors.sdk.config import ConnectionConfig, ui
from dbchangelab_connectors.sdk.errors import (
    ConfigurationError,
    ConnectionFailed,
    QueryError,
    ReadOnlyViolation,
    TimeoutExceeded,
)
from dbchangelab_connectors.sdk.metadata import DiscoveryMonitor, SnapshotBuilder
from dbchangelab_connectors.sdk.policy import AdapterContext
from dbchangelab_connectors.sdk.types import (
    AccessMode,
    AdapterInfo,
    DatabaseFamily,
    DriverInfo,
    PermissionCheck,
    PermissionReport,
    ServerInfo,
    parse_version,
)

_HEADER = struct.Struct(">Q")  # protocol version 2, message type 1 (info), 48-bit length
_MAX_ANSWER = 8 * 1024 * 1024
_COMMANDS = ("build", "edition", "namespaces", "namespace/", "sets/", "sindex-list:namespace=",
             "udf-list")  # fmt: skip


class AerospikeConfig(ConnectionConfig):
    host: Host
    port: int = port_field(3000)
    operation_timeout_s: int = Field(
        30, ge=1, le=600, title="Operation timeout (s)", json_schema_extra=ui("Advanced", 10)
    )


class AerospikeSession(Session):
    config: AerospikeConfig
    canonicalization_rules = CANONICALIZATION

    def __init__(
        self, adapter: Adapter, config: AerospikeConfig, mode: AccessMode, context: AdapterContext
    ) -> None:
        super().__init__(adapter, config, mode, context)
        context.host_policy.check(config.host, config.port)
        self._timeout = min(config.operation_timeout_s, context.max_operation_timeout_s)
        try:
            self._socket = socket.create_connection(
                (config.host, config.port), timeout=config.connect_timeout_s
            )
        except TimeoutError:
            raise TimeoutExceeded("connect timeout exceeded") from None
        except OSError as exc:
            raise ConnectionFailed(f"could not connect: {type(exc).__name__}") from None
        self._socket.settimeout(self._timeout)

    def _receive(self, length: int) -> bytes:
        parts = bytearray()
        while len(parts) < length:
            chunk = self._socket.recv(length - len(parts))
            if not chunk:
                raise ConnectionFailed("the server closed the connection")
            parts += chunk
        return bytes(parts)

    def _info(self, command: str) -> str:
        if not command.startswith(_COMMANDS) or "\n" in command or ";" in command:
            raise ReadOnlyViolation(f"{command!r} is not one of the commands the adapter may send")
        payload = f"{command}\n".encode()
        try:
            self._socket.sendall(_HEADER.pack(2 << 56 | 1 << 48 | len(payload)) + payload)
            (header,) = _HEADER.unpack(self._receive(_HEADER.size))
            length = header & 0xFFFFFFFFFFFF
            if header >> 48 != 0x0201 or length > _MAX_ANSWER:
                raise ConfigurationError("This server does not answer like Aerospike.")
            answer = self._receive(length).decode()
        except TimeoutError:
            # The late answer would be taken for the next one.
            self.close()
            raise TimeoutExceeded("the server did not answer in time") from None
        except (OSError, UnicodeDecodeError) as exc:
            raise ConnectionFailed(f"the connection broke: {type(exc).__name__}") from None
        value = answer.rstrip("\n").partition("\t")[2]
        if value.startswith(("ERROR", "FAIL")):
            raise QueryError(value[:500])
        return value

    def _close(self) -> None:
        self._socket.close()

    def server_info(self) -> ServerInfo:
        version, edition = self._info("build"), self._info("edition")
        if not edition.startswith("Aerospike"):
            raise ConfigurationError("This server is not Aerospike.")
        return ServerInfo(
            engine="aerospike",
            version=version,
            version_tuple=parse_version(version),
            details={"edition": edition, "ssl": False},
        )

    def ping(self) -> None:
        self._info("build")

    def check_permissions(self) -> PermissionReport:
        return PermissionReport(
            account="anonymous",
            can_write=True,
            checks=[
                PermissionCheck(
                    name="connect",
                    granted=True,
                    detail="Connected.",
                    required_for=["connection.basic"],
                ),
                PermissionCheck(
                    name="write_privileges",
                    granted=True,
                    detail="The server has no accounts here: whoever reaches it can change it.",
                    remediation="Limit who can reach the server's ports.",
                ),
            ],
        )

    def probe_capabilities(self) -> CapabilityProfile:
        return self.adapter.declared_capabilities

    def _discover(self, builder: SnapshotBuilder, monitor: DiscoveryMonitor) -> dict[str, Any]:
        return discover_aerospike(self._info, builder, monitor)


class AerospikeAdapter(Adapter):
    info = AdapterInfo(
        id="aerospike",
        display_name="Aerospike",
        family=DatabaseFamily.KEY_VALUE,
        engine="aerospike",
        driver=DriverInfo(package="socket (Python standard library)", license="PSF-2.0"),
        query_languages=[],
        description="Aerospike 8 Community edition through its info protocol.",
        documentation_url="https://aerospike.com/docs/",
    )
    config_model = AerospikeConfig
    declared_capabilities = CapabilityProfile.build(
        cap(
            "connection.basic",
            P,
            "Without accounts only: those of the Enterprise edition are not supported.",
        ),
        cap("connection.tls", U, "TLS needs the Enterprise edition: the traffic is not encrypted."),
        cap("connection.timeouts", S),
        cap("connection.read_only_session", U, "There are no read-only sessions."),
        cap("connection.read_only_guard", S, "Only a fixed list of reading commands is sent."),
        cap("server.version", S),
        cap("server.health", S),
        cap("permissions.probe", P, "Without accounts everyone can write; that is reported."),
        cap("query.read", U, "Records are never read."),
        cap(
            "metadata.discovery",
            P,
            "Namespace settings, sets, secondary indexes and UDF modules of one node. Bins are "
            "not listed.",
        ),
        cap("schema.snapshot", P, "Not read in one consistent snapshot."),
        cap("schema.fingerprint", S),
        cap("schema.diff", S),
        cap("engine.transactions", U, "Multi-record transactions need the Enterprise edition."),
        cap("engine.transactional_ddl", U),
    )

    def _open(
        self, config: ConnectionConfig, context: AdapterContext, mode: AccessMode
    ) -> AerospikeSession:
        assert isinstance(config, AerospikeConfig)
        session = AerospikeSession(self, config, mode, context)
        try:
            session.server_info()
        except Exception:
            session.close()
            raise
        return session
