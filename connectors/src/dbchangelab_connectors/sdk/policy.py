"""Platform safety policies passed to every adapter.

* ``HostPolicy`` blocks network destinations that must never be reached from a
  database connection (cloud metadata endpoints by default), mitigating SSRF.
* ``FilesystemPolicy`` restricts file-based engines (SQLite) to allow-listed
  directories so that a connection cannot read arbitrary server files.
"""

from __future__ import annotations

import ipaddress
import socket
from dataclasses import dataclass, field
from pathlib import Path

from dbchangelab_connectors.sdk.errors import ConnectionFailed, PolicyViolation

DEFAULT_BLOCKED_NETWORKS = (
    "169.254.0.0/16",  # link-local, includes cloud metadata 169.254.169.254
    "fe80::/10",  # IPv6 link-local
    "fd00:ec2::254/128",  # AWS IPv6 metadata endpoint
    "0.0.0.0/8",
)


@dataclass(frozen=True)
class HostPolicy:
    blocked_networks: tuple[str, ...] = DEFAULT_BLOCKED_NETWORKS

    def check_literal(self, host: str) -> None:
        """Like ``check``, but only for an address; a name is left to whoever resolves it."""
        try:
            ipaddress.ip_address(host)
        except ValueError:
            return
        self.check(host)

    def check(self, host: str, port: int | None = None) -> None:
        """Resolve ``host`` and refuse if any address is in a blocked network.

        Limitation: the driver resolves the name again when it connects, so a DNS
        record that changes between the two lookups (DNS rebinding) is not caught.
        """
        nets = [ipaddress.ip_network(n) for n in self.blocked_networks]
        try:
            infos = socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)
        except socket.gaierror as exc:
            raise ConnectionFailed(
                f"could not resolve host '{host}'", native_class="gaierror", retryable=False
            ) from exc
        for info in infos:
            raw = str(info[4][0]).split("%", 1)[0]
            addr = ipaddress.ip_address(raw)
            if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped:
                addr = addr.ipv4_mapped
            for net in nets:
                if addr.version == net.version and addr in net:
                    raise PolicyViolation(
                        f"connections to {addr} are blocked by the platform policy ({net})"
                    )


@dataclass(frozen=True)
class FilesystemPolicy:
    allowed_dirs: tuple[str, ...] = ()

    def resolve(self, path: str) -> Path:
        if not self.allowed_dirs:
            raise PolicyViolation(
                "file-based databases are disabled: no allowed directories are configured "
                "(DBCL_SQLITE_ALLOWED_DIRS)"
            )
        resolved = Path(path).expanduser().resolve(strict=False)
        for allowed in self.allowed_dirs:
            base = Path(allowed).expanduser().resolve(strict=False)
            if resolved == base or base in resolved.parents:
                return resolved
        raise PolicyViolation("the database file is outside the allowed directories")


@dataclass(frozen=True)
class AdapterContext:
    host_policy: HostPolicy = field(default_factory=HostPolicy)
    filesystem_policy: FilesystemPolicy = field(default_factory=FilesystemPolicy)
    application_name: str = "dbchangelab"
    # Upper bound applied to every operation timeout the adapter configures.
    max_operation_timeout_s: int = 30
