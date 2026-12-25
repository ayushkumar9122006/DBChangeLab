#!/usr/bin/env python3
"""Deploy the production stack on this machine, check its hardening, destroy it, restore it.

    python3 scripts/production_drill.py [--build]

Uses its own Compose project, temporary secrets and ports 8443/8081 on 127.0.0.1, and removes
all of it afterwards. It never touches a stack with another project name. Exits non-zero on
the first failed check.
"""

from __future__ import annotations

import argparse
import http.cookiejar
import json
import os
import ssl
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
PRODUCTION = ROOT / "infrastructure" / "production"
BASE = "https://localhost:8443"
EMAIL, PASSWORD = "drill@example.com", "throwaway-passphrase-0001"  # gitleaks:allow


def check(condition: bool, what: str) -> None:
    if not condition:
        raise SystemExit(f"FAIL: {what}")
    print(f"ok: {what}")


class Client:
    def __init__(self, context: ssl.SSLContext) -> None:
        self.jar = http.cookiejar.CookieJar()

        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *args: Any) -> None:
                return None

        self.opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}),
            urllib.request.HTTPSHandler(context=context),
            urllib.request.HTTPCookieProcessor(self.jar),
            NoRedirect,
        )

    def call(
        self, method: str, url: str, body: Any = None, headers: dict[str, str] | None = None
    ) -> tuple[int, Any, Any]:
        sent = {"content-type": "application/json", **(headers or {})}
        for cookie in self.jar:
            if cookie.name == "dbcl_csrf":
                sent["X-CSRF-Token"] = cookie.value or ""
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(  # noqa: S310
            url if url.startswith("http") else BASE + url, data=data, headers=sent, method=method
        )
        try:
            with self.opener.open(request, timeout=60) as response:
                status, raw, got = response.status, response.read(), response.headers
        except urllib.error.HTTPError as error:
            status, raw, got = error.code, error.read(), error.headers
        try:
            return status, json.loads(raw), got
        except ValueError:
            return status, raw.decode(errors="replace"), got


def load_check(client: Client, paths: dict[str, str], total: int = 2000, width: int = 20) -> None:
    """Measure, do not judge: latency depends on the machine. Only errors fail the check."""

    def timed(url: str) -> tuple[int, float]:
        start = time.perf_counter()
        status = client.call("GET", url)[0]
        return status, (time.perf_counter() - start) * 1000

    print(f"load: {total} requests per endpoint, {width} at once, {os.cpu_count()} CPUs shared "
          "with the client, a new TLS connection per request")  # fmt: skip
    for name, url in paths.items():
        start = time.perf_counter()
        with ThreadPoolExecutor(width) as pool:
            results = list(pool.map(timed, [url] * total))
        elapsed = time.perf_counter() - start
        times = sorted(t for _, t in results)
        print(f"load: {name}: {total / elapsed:.0f} req/s, p50 {times[total // 2]:.0f} ms, "
              f"p95 {times[total * 95 // 100]:.0f} ms, p99 {times[total * 99 // 100]:.0f} ms")  # fmt: skip
        check(all(s == 200 for s, _ in results), f"no errors under load: {name}")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--build", action="store_true", help="build the images first")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as scratch:
        secrets = Path(scratch) / "secrets"
        subprocess.run([PRODUCTION / "init-secrets.sh", secrets], check=True)
        env = {
            **os.environ,
            "COMPOSE_PROJECT_NAME": "dbcl-drill",
            "SECRETS_DIR": str(secrets),
            "BIND_ADDRESS": "127.0.0.1",
            "HTTPS_PORT": "8443",
            "HTTP_PORT": "8081",
            "PROMETHEUS_PORT": "9091",
            "COMPOSE_PROFILES": "monitoring",
        }

        def compose(*words: str, **kw: Any) -> str:
            command = ["docker", "compose", "-f", str(PRODUCTION / "compose.yml")]
            extra = os.environ.get("DRILL_COMPOSE_OVERRIDE")
            if extra:
                command += ["-f", extra]
            done = subprocess.run(
                [*command, *words], env=env, check=True, text=True, capture_output=True, **kw
            )
            return done.stdout

        def up(*more: str) -> None:
            compose("up", "-d", "--wait", "--wait-timeout", "300", *more)

        context = ssl.create_default_context(cafile=str(secrets / "tls_cert.pem"))
        try:
            up("--build" if args.build else "--no-build")
            drill(Client(context), Client(context), compose, up, env, secrets, Path(scratch))
            print("production drill passed")
        except subprocess.CalledProcessError as error:
            print(error.stdout, error.stderr, sep="\n", file=sys.stderr)
            raise SystemExit("FAIL: a command failed") from None
        except SystemExit:
            print(compose("logs", "--no-color", "--tail", "60"), file=sys.stderr)
            raise
        finally:
            compose("down", "-v", "--remove-orphans")


def drill(
    client: Client,
    anonymous: Client,
    compose: Any,
    up: Any,
    env: dict[str, str],
    secrets: Path,
    scratch: Path,
) -> None:
    status, body, headers = client.call("GET", "/readyz")
    check(status == 200 and body["status"] == "ok", "ready over TLS with the generated certificate")
    status, _, headers = client.call("GET", "/")
    check("max-age" in headers.get("Strict-Transport-Security", ""), "HSTS is sent")
    status, _, headers = anonymous.call("GET", "http://localhost:8081/x")
    check(status == 301 and headers["Location"].startswith("https://"), "HTTP redirects to HTTPS")
    status, body, _ = client.call("GET", "/metrics")
    check(status == 404 and "dbcl_" not in str(body), "metrics are not exposed by the web server")
    status, _, _ = client.call("GET", "/api/docs")
    check(status == 404, "API documentation is off in production")
    account = {"email": "x@example.com", "password": PASSWORD, "display_name": "X"}
    status, _, _ = anonymous.call("POST", "/api/v1/auth/register", account)
    check(status == 403, "self-registration is closed")

    check(compose("exec", "-T", "api", "id", "-u").strip() == "10001", "the API is not root")
    probe = "import pathlib\ntry: pathlib.Path('/app/x').touch(); print('writable')\nexcept OSError: print('read-only')"
    check(
        compose("exec", "-T", "api", "python", "-c", probe).strip() == "read-only",
        "the API filesystem is read-only",
    )
    owner = compose(
        "exec", "-T", "postgres", "psql", "-U", "postgres", "-d", "dbchangelab", "-tAc",
        "select rolsuper from pg_roles where rolname = 'dbchangelab_owner'",
    )  # fmt: skip
    check(owner.strip() == "f", "the database owner is not a superuser")

    compose(
        "run", "--rm", "-T", "-e", f"DBCL_NEW_USER_PASSWORD={PASSWORD}", "scheduler",
        "python", "-m", "app.admin", "create-user", EMAIL,
    )  # fmt: skip
    login = {"email": EMAIL, "password": PASSWORD}
    status, _, _ = client.call("POST", "/api/v1/auth/login", login)
    check(status == 200, "an account created by the operator can sign in")
    check(all(c.secure for c in client.jar), "session cookies are Secure")
    _, org, _ = client.call("POST", "/api/v1/organizations", {"name": "Drill"})
    base = f"/api/v1/organizations/{org['id']}"
    _, project, _ = client.call("POST", f"{base}/projects", {"name": "Drill"})
    connections = f"{base}/projects/{project['id']}/connections"
    status, connection, _ = client.call(
        "POST",
        connections,
        {
            "name": "internal",
            "adapter_id": "postgresql",
            "environment": "development",
            "config": {
                "host": "postgres",
                "database": "dbchangelab",
                "username": "dbchangelab_owner",
                "sslmode": "disable",
            },
            "secrets": {"password": (secrets / "db_owner_password").read_text()},
        },
    )
    check(status == 201, "a connection with an encrypted secret is saved")

    # Three workers, one job each must run exactly once.
    up("--no-build", "--no-recreate", "--scale", "worker=3")
    running = compose("ps", "--status", "running", "-q", "worker").split()
    check(len(running) == 3, "workers scale to three")
    snapshots = f"{connections}/{connection['id']}/snapshots"
    _, job, _ = client.call("POST", snapshots)
    for _ in range(90):
        _, job, _ = client.call("GET", f"{base}/jobs/{job['id']}")
        if job["status"] not in ("queued", "running"):
            break
        time.sleep(1)
    check(job["status"] == "succeeded" and job["attempts"] == 1, "a scaled worker ran the job once")

    fetch = (
        "import urllib.request,pathlib\n"
        "t=pathlib.Path('/run/secrets/metrics_token').read_text()\n"
        "r=urllib.request.Request('http://127.0.0.1:8000/metrics',headers={'authorization':'Bearer '+t})\n"
        "print(urllib.request.urlopen(r).read().decode())"
    )
    metrics = compose("exec", "-T", "api", "python", "-c", fetch)
    check(
        "dbcl_http_requests_total" in metrics
        and 'dbcl_jobs_executed_total{kind="schema.snapshot",status="succeeded"} 1' in metrics,
        "metrics report requests and the job",
    )

    for _ in range(30):
        status, targets, _ = anonymous.call("GET", "http://127.0.0.1:9091/api/v1/targets")
        health = [t["health"] for t in targets["data"]["activeTargets"]]
        if health == ["up"]:
            break
        time.sleep(2)
    check(health == ["up"], "Prometheus scrapes the API with the token")

    load_check(client, {"readiness": "/readyz", "project list": f"{base}/projects"})

    # Backup, lose everything, restore.
    dump = subprocess.run(
        [PRODUCTION / "backup.sh", scratch / "backups"],
        env=env, check=True, text=True, capture_output=True,
    ).stdout.strip()  # fmt: skip
    check(Path(dump).stat().st_size > 0, "backup.sh wrote a readable dump")
    compose("down", "-v")
    up("--no-build")
    status, _, _ = client.call("POST", "/api/v1/auth/login", login)
    check(status == 401, "after losing the volumes the account is gone")
    subprocess.run(
        [PRODUCTION / "restore.sh", dump, "--yes"], env=env, check=True, capture_output=True
    )
    status, _, _ = client.call("POST", "/api/v1/auth/login", login)
    check(status == 200, "restore.sh brings the account back")
    status, result, _ = client.call("POST", f"{connections}/{connection['id']}/test")
    check(status == 200 and result["ok"], "the restored secret decrypts and connects")

    old_key = (secrets / "secrets_kek").read_text()
    rotation = subprocess.run(
        [PRODUCTION / "rotate-key.sh"], env=env, check=True, text=True, capture_output=True
    )
    check("re-wrapped 1 data key" in rotation.stdout, "rotate-key.sh re-wrapped the data key")
    check((secrets / "secrets_kek").read_text() != old_key, "the encryption key changed")
    (secrets / "secrets_previous_keks").write_text("")
    compose("up", "-d", "--no-deps", "--force-recreate", "--wait", "api")
    status, result, _ = client.call("POST", f"{connections}/{connection['id']}/test")
    check(status == 200 and result["ok"], "the secret still decrypts without the old key")

    # Last: it exhausts the login limit. A forged address must not reset it.
    codes = [
        anonymous.call(
            "POST",
            "/api/v1/auth/login",
            {"email": EMAIL, "password": "wrong-passphrase-000"},
            {"X-Forwarded-For": f"203.0.113.{n}"},
        )[0]
        for n in range(25)
    ]
    check(429 in codes, "a forged X-Forwarded-For does not avoid the login rate limit")


if __name__ == "__main__":
    main()
