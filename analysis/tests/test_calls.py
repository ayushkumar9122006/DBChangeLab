"""Static call and enqueue relations between code in the scanned repository."""

from pathlib import Path

from dbchangelab_analysis import ScanResult

from .helpers import scan


def edges(result: ScanResult) -> set[tuple[str, str, str]]:
    """(kind, caller, callee) with each side as path::symbol or [component name]."""
    names = {c.id: c.name for c in result.components}

    def side(ref) -> str:
        if ref.component_id:
            return f"[{names[ref.component_id]}]"
        return f"{ref.path}::{ref.symbol}"

    return {(c.kind.value, side(c.caller), side(c.callee)) for c in result.calls}


def test_python_calls_resolve_locally_and_through_one_import(tmp_path: Path) -> None:
    result = scan(
        tmp_path,
        {
            "app/repo.py": """
                from sqlalchemy import text

                def load_orders(session):
                    return session.execute(text("SELECT id FROM orders"))

                class Orders:
                    @staticmethod
                    def recent(session):
                        return load_orders(session)

                    def helper(self):
                        return self.recent(None)
            """,
            "app/api.py": """
                import json
                from fastapi import FastAPI
                from app import repo
                from app.repo import load_orders, Orders

                app = FastAPI()

                def recent(session):
                    return 1

                @app.get("/orders")
                def list_orders():
                    json.dumps({})          # a library call: not kept
                    print("x")              # a builtin: not kept
                    load_orders(None)
                    repo.load_orders(None)
                    Orders.recent(None)
                    return helper()

                def helper():
                    def inner():
                        return recent(None)
                    return inner()
            """,
        },
    )
    got = edges(result)
    assert got == {
        ("calls", "app/repo.py::Orders.recent", "app/repo.py::load_orders"),
        ("calls", "app/repo.py::Orders.helper", "app/repo.py::Orders.recent"),
        ("calls", "[GET /orders]", "app/repo.py::load_orders"),
        ("calls", "[GET /orders]", "app/repo.py::Orders.recent"),
        ("calls", "[GET /orders]", "app/api.py::helper"),
        ("calls", "app/api.py::helper", "app/api.py::helper.inner"),
        ("calls", "app/api.py::helper.inner", "app/api.py::recent"),
    }
    assert {c.certainty.value for c in result.calls} == {"inferred"}
    assert all("resolved by name" in c.reason for c in result.calls)


def test_method_bodies_do_not_see_class_attributes_as_names(tmp_path: Path) -> None:
    # Inside a method, ``run()`` is the module function, not the method named run.
    result = scan(
        tmp_path,
        {
            "w.py": """
                def run():
                    return 1

                class Worker:
                    def run(self):
                        return 0

                    def go(self):
                        return run()
            """,
        },
    )
    assert edges(result) == {("calls", "w.py::Worker.go", "w.py::run")}


def test_celery_delay_and_send_task_link_endpoint_to_job(tmp_path: Path) -> None:
    result = scan(
        tmp_path,
        {
            "app/tasks.py": """
                from celery import Celery

                celery_app = Celery("x")

                @celery_app.task(name="orders.receipt")
                def send_receipt(order_id):
                    return order_id

                def not_a_task(x):
                    return x
            """,
            "app/main.py": """
                from fastapi import FastAPI
                from app.tasks import send_receipt, not_a_task, celery_app

                app = FastAPI()

                @app.post("/orders")
                def create():
                    send_receipt.delay(1)
                    not_a_task.delay(2)      # not a recognised job: no enqueue relation
                    celery_app.send_task("orders.receipt", args=[1])
                    return 1
            """,
        },
    )
    got = edges(result)
    assert ("enqueues", "[POST /orders]", "[orders.receipt]") in got
    assert not any("not_a_task" in callee for _, _, callee in got)
    enqueues = [c for c in result.calls if c.kind.value == "enqueues"]
    assert len(enqueues) == 2  # .delay() and send_task, at different lines
    assert {c.location.line for c in enqueues} == {8, 10}


def test_bullmq_queue_add_links_to_worker_across_files(tmp_path: Path) -> None:
    result = scan(
        tmp_path,
        {
            "src/queues.ts": """
                import { Queue } from "bullmq";
                export const emailQueue = new Queue("email");
            """,
            "src/worker.ts": """
                import { Worker } from "bullmq";
                export const w = new Worker("email", async (job) => { await send(job.data); });
                async function send(data: unknown) { return data; }
            """,
            "src/routes.ts": """
                import express from "express";
                import { emailQueue } from "./queues";
                import { format } from "./util";
                const app = express();
                app.post("/signup", async (req, res) => {
                  await emailQueue.add("welcome", { to: format(req.body.email) });
                  res.end();
                });
            """,
            "src/util.ts": """
                export function format(x: string) { return x.trim(); }
                export class Svc {
                  run() { return this.helper(); }
                  helper() { return format("a"); }
                }
            """,
        },
    )
    got = edges(result)
    assert ("enqueues", "[POST /signup]", "[email]") in got
    assert ("calls", "[POST /signup]", "src/util.ts::format") in got
    assert ("calls", "[email]", "src/worker.ts::send") in got
    assert ("calls", "src/util.ts::Svc.run", "src/util.ts::Svc.helper") in got
    assert ("calls", "src/util.ts::Svc.helper", "src/util.ts::format") in got


def test_module_level_and_recursive_calls_are_not_relations(tmp_path: Path) -> None:
    result = scan(
        tmp_path,
        {
            "m.py": """
                def f(n):
                    return f(n - 1) if n else 0

                f(3)
            """,
        },
    )
    assert result.calls == []
