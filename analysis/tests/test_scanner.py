import json
import os
from pathlib import Path

import pytest

from dbchangelab_analysis import (
    FileStatus,
    InventoryLimits,
    ScanCancelled,
    ScanMonitor,
    ScanOptions,
    scan_directory,
)
from dbchangelab_analysis import scanner as scanner_module
from dbchangelab_analysis.scanner import resolve_module

from .helpers import facts, scan

SECRET = "s3cr3t-value-that-must-not-leak"  # gitleaks:allow


def status(result, path: str) -> FileStatus:
    return next(f.status for f in result.files if f.path == path)


def test_inventory_skips_vendor_dirs_secrets_binaries_and_symlinks(tmp_path: Path) -> None:
    result = scan(
        tmp_path,
        {
            "app.py": "import psycopg\n",
            "node_modules/pkg/index.js": "require('pg')\n",
            ".git/hooks/x.py": "print(1)\n",
            ".env": f"DATABASE_URL=postgresql://u:{SECRET}@db/x\n",
            ".env.example": "DATABASE_URL=\n",
            "keys/server.pem": SECRET,
            "static/app.min.js": "var a=1;",
            "Main.java": "class Main {}",
        },
    )
    (tmp_path / "blob.py").write_bytes(b"\x00\x01binary")
    (tmp_path / "link.py").symlink_to(tmp_path / "app.py")
    result = scan_directory(tmp_path)
    paths = {f.path for f in result.files}
    assert "node_modules/pkg/index.js" not in paths
    assert ".git/hooks/x.py" not in paths
    assert "link.py" not in paths
    assert status(result, ".env") == FileStatus.SKIPPED_SENSITIVE
    assert status(result, "keys/server.pem") == FileStatus.SKIPPED_SENSITIVE
    assert ".env.example" not in paths  # not a language file, and not sensitive
    assert status(result, "blob.py") == FileStatus.SKIPPED_BINARY
    assert status(result, "static/app.min.js") == FileStatus.SKIPPED_GENERATED
    assert status(result, "Main.java") == FileStatus.NOT_ANALYZED
    assert status(result, "app.py") == FileStatus.ANALYZED
    assert next(f.sha256 for f in result.files if f.path == ".env") is None
    assert SECRET not in result.model_dump_json()
    assert any("java (1)" in limitation for limitation in result.limitations)


def test_file_and_size_limits_make_the_result_incomplete(tmp_path: Path) -> None:
    for i in range(5):
        (tmp_path / f"m{i}.py").write_text("x = 1\n")
    (tmp_path / "big.py").write_text("x = 1\n" * 1000)
    result = scan_directory(
        tmp_path, ScanOptions(limits=InventoryLimits(max_files=3, max_file_bytes=100))
    )
    assert not result.complete
    assert len(result.files) == 3
    assert any("file limit" in d.message for d in result.diagnostics)

    result = scan_directory(tmp_path, ScanOptions(limits=InventoryLimits(max_file_bytes=100)))
    assert result.complete
    assert status(result, "big.py") == FileStatus.SKIPPED_LARGE


def test_time_limit_and_cancellation(tmp_path: Path) -> None:
    for i in range(3):
        (tmp_path / f"m{i}.py").write_text("x = 1\n")
    result = scan_directory(tmp_path, ScanOptions(time_limit_s=0))
    assert not result.complete
    assert any("time limit" in d.message for d in result.diagnostics)

    with pytest.raises(ScanCancelled):
        scan_directory(tmp_path, monitor=ScanMonitor(cancelled=lambda: True))

    seen: list[tuple[int, int]] = []
    scan_directory(
        tmp_path, monitor=ScanMonitor(progress=lambda d, t: seen.append((d, t)), every=1)
    )
    assert seen[-1] == (3, 3)


def test_detector_failure_is_reported_not_hidden(tmp_path: Path, monkeypatch) -> None:
    (tmp_path / "ok.py").write_text("import psycopg\n")
    (tmp_path / "bad.ts").write_text("const a = 1;\n")

    def boom(ctx, root):
        raise ValueError("bug")

    monkeypatch.setattr(scanner_module.javascript, "detect", boom)
    result = scan_directory(tmp_path)
    assert status(result, "bad.ts") == FileStatus.FAILED
    assert status(result, "ok.py") == FileStatus.ANALYZED
    assert any(d.path == "bad.ts" and "ValueError" in d.message for d in result.diagnostics)


def test_syntax_errors_are_recovered_and_flagged(tmp_path: Path) -> None:
    result = scan(
        tmp_path,
        {
            "broken.py": """
                import psycopg
                def f(cur):
                    cur.execute("SELECT id FROM orders")
                def g(:
                    pass
            """
        },
    )
    assert status(result, "broken.py") == FileStatus.PARSE_ERRORS
    assert facts(result, name="orders", op="read")


def test_results_are_deterministic(tmp_path: Path) -> None:
    files = {
        "a.py": "import psycopg\ndef f(c):\n    c.execute('SELECT * FROM t')\n",
        "b/c.ts": "import { Pool } from 'pg';\nconst p = new Pool();\np.query('DELETE FROM t');\n",
    }
    first = scan(tmp_path, files).model_dump(exclude={"duration_ms"})
    second = scan_directory(tmp_path).model_dump(exclude={"duration_ms"})
    assert json.dumps(first, sort_keys=True) == json.dumps(second, sort_keys=True)


def test_resolve_module() -> None:
    paths = {
        "svc/app/db.py",
        "svc/app/__init__.py",
        "svc/app/sub/__init__.py",
        "web/src/lib/db.ts",
        "web/src/lib/index.ts",
    }
    assert resolve_module("svc/app/main.py", "python", "app.db", paths) == "svc/app/db.py"
    assert resolve_module("svc/app/main.py", "python", ".db", paths) == "svc/app/db.py"
    assert resolve_module("svc/app/sub/x.py", "python", "..db", paths) == "svc/app/db.py"
    assert resolve_module("svc/app/main.py", "python", "sqlalchemy", paths) is None
    assert (
        resolve_module("web/src/routes/a.ts", "typescript", "../lib/db.js", paths)
        == "web/src/lib/db.ts"
    )
    assert (
        resolve_module("web/src/routes/a.ts", "typescript", "../lib", paths)
        == "web/src/lib/index.ts"
    )
    assert resolve_module("web/src/routes/a.ts", "typescript", "pg", paths) is None


def test_clients_imported_from_other_modules(tmp_path: Path) -> None:
    result = scan(
        tmp_path,
        {
            "app/db.py": """
                import os
                import redis
                from pymongo import MongoClient
                cache = redis.Redis.from_url(os.environ["REDIS_URL"])
                events = MongoClient(os.environ["MONGO_URL"]).shop.events
            """,
            "app/views.py": """
                from app.db import cache, events as ev
                def handler(user_id):
                    cache.get(f"user:{user_id}")
                    ev.find_one({"user_id": user_id})
            """,
            "web/clients.ts": """
                import Redis from "ioredis";
                export const redis = new Redis(process.env.REDIS_URL);
            """,
            "web/route.ts": """
                import { redis as r } from "./clients";
                export async function get(id: string) { return r.hgetall(`cart:${id}`); }
            """,
        },
    )
    assert facts(result, name="user:*", kind="key_pattern", op="read", path="app/views.py")
    assert facts(result, name="events", kind="collection", op="read", path="app/views.py")
    assert facts(result, name="cart:*", kind="key_pattern", op="read", path="web/route.ts")


def test_facts_attach_to_innermost_component(tmp_path: Path) -> None:
    result = scan(
        tmp_path,
        {
            "api.py": """
                import psycopg
                from fastapi import FastAPI
                app = FastAPI()
                @app.get("/orders")
                def list_orders(conn):
                    return conn.execute("SELECT * FROM orders").fetchall()
                def helper(conn):
                    conn.execute("SELECT * FROM customers")
            """
        },
    )
    endpoint = next(c for c in result.components if c.kind.value == "endpoint")
    assert facts(result, name="orders")[0].component_id == endpoint.id
    assert facts(result, name="customers")[0].component_id is None


def test_connection_strings_are_never_stored(tmp_path: Path) -> None:
    url = f"postgresql://admin:{SECRET}@db.internal:5432/shop"
    result = scan(
        tmp_path,
        {
            "db.py": f'import psycopg\nconn = psycopg.connect("{url}")\n',
            "db.ts": f'import {{ Pool }} from "pg";\nconst pool = new Pool("{url}");\n',
            "q.py": f"import psycopg\ndef f(c):\n    c.execute(\"SELECT * FROM dblink('{url}', 'x') AS t(a int)\")\n",
        },
    )
    dumped = result.model_dump_json()
    assert SECRET not in dumped
    connections = [c for c in result.components if c.kind.value == "connection"]
    assert {c.attributes["config_source"] for c in connections} == {"literal (value not stored)"}


def test_scan_never_follows_symlinked_directories(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "x.py").write_text("import psycopg\n")
    repo = tmp_path / "repo"
    repo.mkdir()
    os.symlink(outside, repo / "linked")
    result = scan_directory(repo)
    assert result.files == []
