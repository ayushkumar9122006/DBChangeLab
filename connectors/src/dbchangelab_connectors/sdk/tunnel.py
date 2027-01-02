"""Reaching a database through an SSH server (a bastion or jump host).

The SSH server must present the host key entered with the connection: an unknown key is refused,
never learned. Forwarding listens on 127.0.0.1 for as long as the session is open.
"""

from __future__ import annotations

import base64
import binascii
import contextlib
import io
import select
import socket
import threading
from typing import Any

from pydantic import Field, model_validator

from dbchangelab_connectors.sdk.config import ConnectionConfig, SecretField, ui
from dbchangelab_connectors.sdk.errors import AdapterError, ConfigurationError, ConnectionFailed
from dbchangelab_connectors.sdk.policy import AdapterContext

GROUP = "SSH tunnel"


class SshTunnelFields(ConnectionConfig):
    ui_groups = ["Connection", "Authentication", "TLS", GROUP, "Advanced"]

    ssh_host: str | None = Field(
        None,
        max_length=253,
        pattern=r"^[^\s/@]+$",
        title="SSH server",
        description="Leave empty to connect directly. The database host above is then looked up "
        "by the SSH server, not by this platform.",
        json_schema_extra=ui(GROUP, 10),
    )
    ssh_port: int = Field(22, ge=1, le=65535, title="SSH port", json_schema_extra=ui(GROUP, 20))
    ssh_username: str | None = Field(
        None, max_length=255, title="SSH username", json_schema_extra=ui(GROUP, 30)
    )
    ssh_private_key: SecretField | None = Field(
        None,
        max_length=65536,
        title="SSH private key",
        description="In OpenSSH or PEM form, without a passphrase.",
        json_schema_extra=ui(GROUP, 40, **{"x-ui-widget": "textarea"}),
    )
    ssh_host_key: str | None = Field(
        None,
        max_length=4096,
        title="SSH host key",
        description="The server's public key, e.g. 'ssh-ed25519 AAAA…' (run ssh-keyscan from a "
        "place you trust). A server with another key is refused.",
        json_schema_extra=ui(GROUP, 50),
    )

    @model_validator(mode="after")
    def _complete(self) -> SshTunnelFields:
        if self.ssh_host and not (self.ssh_username and self.ssh_private_key and self.ssh_host_key):
            raise ValueError("an SSH tunnel needs a username, a private key and the host key")
        return self


def _host_key(line: str) -> tuple[str, bytes]:
    """(type, key) from 'type base64', with or without a leading host name as in known_hosts."""
    parts = line.split()
    for i, part in enumerate(parts[:-1]):
        if part.startswith(("ssh-", "ecdsa-")):
            with contextlib.suppress(binascii.Error, ValueError):
                return part, base64.b64decode(parts[i + 1], validate=True)
    raise ConfigurationError("the SSH host key must look like 'ssh-ed25519 AAAA…'")


def _private_key(text: str) -> Any:
    import paramiko

    for kind in (paramiko.Ed25519Key, paramiko.ECDSAKey, paramiko.RSAKey):
        with contextlib.suppress(paramiko.SSHException, ValueError, IndexError, TypeError):
            return kind.from_private_key(io.StringIO(text.strip() + "\n"))
    raise ConfigurationError("the SSH private key could not be read (or it has a passphrase)")


class SshTunnel:
    """Forwards connections on ``127.0.0.1:port`` to the database; ``close`` ends them all."""

    def __init__(self, config: Any, context: AdapterContext) -> None:
        import paramiko

        kind, expected = _host_key(config.ssh_host_key)
        key = _private_key(config.ssh_private_key.get_secret_value())
        context.host_policy.check(config.ssh_host, config.ssh_port)
        # The name is resolved by the SSH server; an address can be judged here.
        context.host_policy.check_literal(config.host)
        self._target = (config.host, config.port)
        self._transport: Any = None
        sock = None
        try:
            sock = socket.create_connection(
                (config.ssh_host, config.ssh_port), timeout=config.connect_timeout_s
            )
            self._transport = paramiko.Transport(sock)
            self._transport.banner_timeout = self._transport.auth_timeout = config.connect_timeout_s
            # Ask for the kind of key that was entered (RSA keys sign in several ways).
            wanted = ("rsa-sha2-512", "rsa-sha2-256") if kind == "ssh-rsa" else (kind,)
            self._transport.get_security_options().key_types = wanted
            self._transport.start_client(timeout=config.connect_timeout_s)
            if self._transport.get_remote_server_key().asbytes() != expected:
                raise ConnectionFailed("the SSH server's host key is not the one entered")
            self._transport.auth_publickey(config.ssh_username, key)
            self._transport.set_keepalive(30)
            self._probe(config.connect_timeout_s)
        except AdapterError:
            self._abandon(sock)
            raise
        except paramiko.AuthenticationException as exc:
            self._abandon(sock)
            raise ConnectionFailed(
                "the SSH server refused the key", native_class=type(exc).__name__
            ) from None
        except (paramiko.SSHException, OSError, EOFError, ValueError) as exc:
            self._abandon(sock)
            raise ConnectionFailed(
                f"the SSH server could not be used: {exc}"[:300], native_class=type(exc).__name__
            ) from None
        self._listener = socket.create_server(("127.0.0.1", 0))
        self.port: int = self._listener.getsockname()[1]
        threading.Thread(target=self._accept, daemon=True, name="dbcl-ssh-accept").start()

    def _abandon(self, sock: socket.socket | None) -> None:
        if self._transport is not None:
            self._transport.close()
        if sock is not None:
            sock.close()

    def _channel(self, timeout: float) -> Any:
        return self._transport.open_channel(
            "direct-tcpip", self._target, ("127.0.0.1", 0), timeout=timeout
        )

    def _probe(self, timeout: float) -> None:
        """Fail now, with the reason, if the SSH server will not or cannot reach the database."""
        import paramiko

        try:
            self._channel(timeout).close()
        except paramiko.ChannelException as exc:
            raise ConnectionFailed(
                f"the SSH server could not reach the database: {exc.text}",
                native_class="ChannelException",
            ) from None

    def _accept(self) -> None:
        while True:
            try:
                client, _ = self._listener.accept()
            except OSError:  # closed
                return
            try:
                channel = self._channel(30)
            except Exception:  # the driver sees a closed connection and reports that
                client.close()
                continue
            threading.Thread(
                target=self._pump, args=(client, channel), daemon=True, name="dbcl-ssh-pump"
            ).start()

    @staticmethod
    def _pump(client: socket.socket, channel: Any) -> None:
        try:
            while True:
                ready, _, _ = select.select([client, channel], [], [], 60)
                if client in ready:
                    data = client.recv(65536)
                    if not data:
                        return
                    channel.sendall(data)
                if channel in ready:
                    data = channel.recv(65536)
                    if not data:
                        return
                    client.sendall(data)
        except (OSError, EOFError, ValueError):
            return
        finally:
            channel.close()
            client.close()

    def close(self) -> None:
        with contextlib.suppress(OSError):
            self._listener.shutdown(socket.SHUT_RDWR)
        self._listener.close()
        self._transport.close()
