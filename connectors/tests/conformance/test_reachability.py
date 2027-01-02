"""Client certificates, SSH tunnels, MongoDB SRV and Redis Sentinel against real servers.

The servers are those of ``compose.yml``; the SSH server is the system's own ``sshd``, started
here as an ordinary user. Skipped where something is missing, unless everything is required.
"""

from __future__ import annotations

import os
import shutil
import socket
import subprocess
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import dns.message
import dns.resolver
import dns.rrset
import pytest
import redis

from dbchangelab_connectors.sdk.adapter import Adapter
from dbchangelab_connectors.sdk.errors import (
    AdapterError,
    AuthenticationFailed,
    ConfigurationError,
    ConnectionFailed,
    PolicyViolation,
)
from dbchangelab_connectors.sdk.policy import AdapterContext, HostPolicy
from dbchangelab_connectors.sdk.registry import AdapterRegistry
from tests.conformance.targets import ADMIN_PASSWORD, CERTS, HOST, RO_PASSWORD, ca

TARGETS = os.environ.get("DBCL_CONFORMANCE_TARGETS", "")
REQUIRED = os.environ.get("DBCL_CONFORMANCE_REQUIRE_ALL") == "1" and "postgresql" in TARGETS
CLIENT = {"client_certificate": ca("cockroach/client.root.crt")}


def _need(condition: bool, what: str) -> None:
    if condition:
        return
    if REQUIRED:
        pytest.fail(f"{what} is missing")
    pytest.skip(f"{what} is missing")


def _port(port: int) -> None:
    with socket.socket() as probe:
        probe.settimeout(2)
        _need(probe.connect_ex((HOST, port)) == 0, f"a server on port {port}")


def _client_key() -> dict[str, str]:
    return {"client_key": (CERTS / "cockroach/client.root.key").read_text()}


def _adapter(registry: AdapterRegistry, name: str) -> Adapter:
    adapter = registry.get(name).adapter
    assert adapter is not None
    return adapter


def _query(registry: AdapterRegistry, context: AdapterContext, engine: str,
           public: dict[str, Any], secrets: dict[str, str], sql: str) -> Any:  # fmt: skip
    adapter = _adapter(registry, engine)
    with adapter.open(adapter.parse_config(public, secrets), context=context) as session:
        return session.query(sql).rows[0][0]  # type: ignore[attr-defined]


# --- client certificates ------------------------------------------------------------------
def test_postgresql_client_certificate(registry: AdapterRegistry, context: AdapterContext) -> None:
    _port(55518)
    public = {"host": HOST, "port": 55518, "database": "postgres", "username": "postgres",
              "sslmode": "verify-full", "ca_certificate": ca()}  # fmt: skip
    password = {"password": ADMIN_PASSWORD}
    with pytest.raises(AdapterError, match="certificate"):
        _query(registry, context, "postgresql", public, password, "select 1")
    user = "select client_dn from pg_stat_ssl where pid = pg_backend_pid()"
    seen = _query(registry, context, "postgresql", public | CLIENT, password | _client_key(), user)
    assert "CN=root" in seen


@pytest.mark.parametrize(("engine", "port"), [("mysql", 33084), ("mariadb", 33114)])
def test_mysql_client_certificate(
    registry: AdapterRegistry, context: AdapterContext, engine: str, port: int
) -> None:
    import pymysql

    _port(port)
    with pymysql.connect(host=HOST, port=port, user="root", password=ADMIN_PASSWORD,
                         ssl={"check_hostname": False}) as admin:  # fmt: skip
        admin.cursor().execute("DROP USER IF EXISTS dbcl_cert")
        admin.cursor().execute(f"CREATE USER dbcl_cert IDENTIFIED BY '{RO_PASSWORD}' REQUIRE X509")
    public = {"host": HOST, "port": port, "username": "dbcl_cert", "ssl_mode": "verify_identity",
              "ca_certificate": ca()}  # fmt: skip
    password = {"password": RO_PASSWORD}
    with pytest.raises(AuthenticationFailed):
        _query(registry, context, engine, public, password, "select 1")
    for mode in ("verify_identity", "required"):
        full = public | CLIENT | {"ssl_mode": mode}
        user = _query(registry, context, engine, full, password | _client_key(), "select user()")
        assert user.startswith("dbcl_cert@")
    with pytest.raises(ConfigurationError, match="sends no client certificate"):
        _query(registry, context, engine, public | CLIENT | {"ssl_mode": "disabled"},
               password | _client_key(), "select 1")  # fmt: skip


def test_redis_client_certificate(registry: AdapterRegistry, context: AdapterContext) -> None:
    _port(63090)
    adapter = _adapter(registry, "redis")
    public = {"host": HOST, "port": 63090, "ca_certificate": ca()}
    with pytest.raises(AdapterError):
        adapter.open(adapter.parse_config(public, {}), context=context)
    with adapter.open(adapter.parse_config(public | CLIENT, _client_key()), context=context) as s:
        assert s.server_info().details["tls"] is True
        directory = Path(s._files._dir)  # type: ignore[attr-defined]
        assert directory.exists()
    assert not directory.exists()  # the key does not outlive the session


def test_mongodb_certificate_is_the_login(
    registry: AdapterRegistry, context: AdapterContext
) -> None:
    from pymongo import MongoClient

    _port(27080)
    subject = "CN=root,O=Cockroach"
    with MongoClient(HOST, 27080, username="admin", password=ADMIN_PASSWORD) as admin:
        external = admin["$external"]
        if not external.command("usersInfo", subject)["users"]:
            external.command("createUser", subject, roles=[{"role": "read", "db": "conformance"}])
    adapter = _adapter(registry, "mongodb")
    public = {"host": HOST, "port": 27080, "database": "conformance", "ca_certificate": ca(),
              "auth_mechanism": "MONGODB-X509"}  # fmt: skip
    with pytest.raises(AdapterError):
        adapter.open(adapter.parse_config(public, {}), context=context)
    config = adapter.parse_config(public | CLIENT, _client_key())
    with adapter.open(config, context=context) as session:
        assert session.check_permissions().account == f"{subject}@$external"


# --- MongoDB SRV and Redis Sentinel ---------------------------------------------------------
@pytest.fixture
def dns_server(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """A DNS server for one cluster; its node's name leads to this machine."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind(("127.0.0.1", 0))

    def serve() -> None:
        while True:
            try:
                data, client = sock.recvfrom(4096)
            except OSError:
                return
            asked = dns.message.from_wire(data)
            answer = dns.message.make_response(asked)
            question = asked.question[0]
            if str(question.name) == "_mongodb._tcp.shop.dbcl.test.":
                if question.rdtype == dns.rdatatype.SRV:
                    answer.answer.append(dns.rrset.from_text(
                        question.name, 60, "IN", "SRV", "0 0 27080 node1.dbcl.test."))  # fmt: skip
            elif str(question.name) != "shop.dbcl.test.":
                answer.set_rcode(dns.rcode.NXDOMAIN)
            sock.sendto(answer.to_wire(), client)

    threading.Thread(target=serve, daemon=True).start()
    resolver = dns.resolver.Resolver(configure=False)
    resolver.nameservers, resolver.port = ["127.0.0.1"], sock.getsockname()[1]
    monkeypatch.setattr(dns.resolver, "default_resolver", resolver)
    lookup = socket.getaddrinfo

    def getaddrinfo(host: Any, *args: Any, **kwargs: Any) -> Any:
        return lookup(HOST if host == "node1.dbcl.test" else host, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    yield
    sock.close()


def test_mongodb_servers_are_found_by_dns(
    registry: AdapterRegistry, context: AdapterContext, dns_server: None
) -> None:
    _port(27080)
    adapter = _adapter(registry, "mongodb")
    public = {"host": "shop.dbcl.test", "srv": True, "database": "conformance",
              "tls": False, "auth_source": "conformance",
              "username": "dbcl_ro"}  # fmt: skip
    secrets = {"password": RO_PASSWORD}
    with adapter.open(adapter.parse_config(public, secrets), context=context) as session:
        assert session.server_info().version.startswith("8.0")
    with pytest.raises(ConnectionFailed, match="DNS names no MongoDB servers"):
        adapter.open(
            adapter.parse_config(public | {"host": "other.dbcl.test"}, secrets), context=context
        )
    # The servers DNS names are judged like any other host.
    strict = AdapterContext(host_policy=HostPolicy(("127.0.0.0/8", "::1/128")))
    with pytest.raises(PolicyViolation):
        adapter.open(adapter.parse_config(public, secrets), context=strict)


def test_redis_sentinel_names_the_master(
    registry: AdapterRegistry, context: AdapterContext
) -> None:
    _port(63093)
    adapter = _adapter(registry, "redis")
    public = {"host": "127.0.0.1", "port": 63093, "tls": False, "sentinel_master": "shop"}
    with adapter.open(adapter.parse_config(public, {}), context=context) as session:
        assert session._raw("INFO", "replication")["role"] == "master"  # type: ignore[attr-defined]
        assert session._raw("INFO", "server")["tcp_port"] == 63091  # type: ignore[attr-defined]
    with pytest.raises(ConnectionFailed, match="knows no master"):
        adapter.open(
            adapter.parse_config(public | {"sentinel_master": "other"}, {}), context=context
        )


def test_redis_cluster_is_read_whole(registry: AdapterRegistry, context: AdapterContext) -> None:
    _port(53101)
    adapter = _adapter(registry, "redis")
    public = {"host": "127.0.0.1", "port": 53101, "tls": False, "cluster": True}
    # Keys that hash to every one of the three masters.
    writers = [redis.Redis(HOST, port) for port in (53101, 53102, 53103)]
    for n in range(300):
        for writer in writers:
            try:
                writer.set(f"shop:order:{n}", "x")
                break
            except redis.exceptions.MovedError:
                continue
    assert all(writer.dbsize() for writer in writers)
    with adapter.open(adapter.parse_config(public, {}), context=context) as session:
        # A key on another master is followed there.
        assert {session.command("GET", f"shop:order:{n}") for n in range(20)} == {"x"}  # type: ignore[attr-defined]
        found = session.discover()
        pattern = next(o for o in found.objects if o.kind == "key_pattern")
        assert pattern.statistics["sampled_keys"] == 300
        assert next(o for o in found.objects if o.kind == "keyspace").statistics["keys"] == 300
    with pytest.raises(ConfigurationError, match="database 0"):
        adapter.open(adapter.parse_config(public | {"db": 1}, {}), context=context)
    for writer in writers:
        writer.flushdb()
        writer.close()


# --- SSH tunnels ---------------------------------------------------------------------------
@pytest.fixture(scope="module")
def ssh(
    tmp_path_factory: pytest.TempPathFactory,
) -> Iterator[tuple[dict[str, Any], dict[str, str]]]:
    sshd = shutil.which("sshd") or "/usr/sbin/sshd"
    _need(Path(sshd).exists(), "sshd")
    home = tmp_path_factory.mktemp("ssh")
    for name in ("host", "client"):
        subprocess.run(
            ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", home / name], check=True
        )
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        port = free.getsockname()[1]
    (home / "config").write_text(
        f"Port {port}\nListenAddress 127.0.0.1\nHostKey {home}/host\nPidFile none\n"
        f"AuthorizedKeysFile {home}/client.pub\nStrictModes no\nPasswordAuthentication no\n"
        "UsePAM no\nPermitRootLogin yes\n"
    )
    if os.getuid() == 0:
        Path("/run/sshd").mkdir(exist_ok=True)
    server = subprocess.Popen([sshd, "-D", "-e", "-f", home / "config"])
    for _ in range(50):
        with socket.socket() as probe:
            if probe.connect_ex(("127.0.0.1", port)) == 0:
                break
        time.sleep(0.1)
    user = subprocess.run(["id", "-un"], capture_output=True, text=True, check=True).stdout.strip()
    yield (
        {"ssh_host": "127.0.0.1", "ssh_port": port, "ssh_username": user,
         "ssh_host_key": (home / "host.pub").read_text()},
        {"ssh_private_key": (home / "client").read_text()},
    )  # fmt: skip
    server.terminate()
    server.wait(10)


Ssh = tuple[dict[str, Any], dict[str, str]]
PG = {"host": "localhost", "port": 55416, "database": "conformance", "username": "dbcl_ro",
      "sslmode": "verify-full"}  # fmt: skip


def test_databases_through_an_ssh_tunnel(
    registry: AdapterRegistry, context: AdapterContext, ssh: Ssh
) -> None:
    _port(55416)
    _port(33084)
    public, secret = ssh
    secrets = {"password": RO_PASSWORD} | secret
    pg = PG | {"ca_certificate": ca()} | public
    adapter = _adapter(registry, "postgresql")
    with adapter.open(adapter.parse_config(pg, secrets), context=context) as session:
        assert session.query("select count(*) from app.customers").rows[0][0] == 25  # type: ignore[attr-defined]
        assert session.server_info().details["ssl"] is True  # checked against the database's name
        assert session.discover().objects  # more than one packet each way
        port = session._conn.info.port  # type: ignore[attr-defined]
    with socket.socket() as probe:
        assert probe.connect_ex(("127.0.0.1", port)) != 0  # closed with the session

    mysql = {"host": "localhost", "port": 33084, "database": "conformance", "username": "dbcl_ro",
             "ssl_mode": "verify_identity", "ca_certificate": ca()}  # fmt: skip
    count = "select count(*) from customers"
    assert _query(registry, context, "mysql", mysql | public, secrets, count) == 25


def test_ssh_servers_and_targets_are_checked(
    registry: AdapterRegistry, context: AdapterContext, ssh: Ssh
) -> None:
    public, secret = ssh
    secrets = {"password": RO_PASSWORD} | secret

    def attempt(**changes: Any) -> None:
        full = PG | {"ca_certificate": ca()} | public | changes
        _query(registry, context, "postgresql", full, secrets, "select 1")

    other = "ssh-ed25519 " + "AAAAC3NzaC1lZDI1NTE5AAAAI" + "A" * 43
    with pytest.raises(ConnectionFailed, match="not the one entered"):
        attempt(ssh_host_key=other)
    with pytest.raises(ConnectionFailed, match="refused the key"):
        attempt(ssh_username="nobody-here")
    with pytest.raises(ConnectionFailed, match="could not reach the database"):
        attempt(port=1)
    with pytest.raises(PolicyViolation):
        attempt(host="169.254.169.254")
    with pytest.raises(PolicyViolation):
        attempt(ssh_host="169.254.169.254")
    with pytest.raises(ConfigurationError, match="needs a username"):
        attempt(ssh_host_key=None)
