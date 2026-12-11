from pathlib import Path

from .helpers import component_names, facts, scan, summary


def test_driver_sql_literal_constant_and_dynamic(tmp_path: Path) -> None:
    result = scan(
        tmp_path,
        {
            "repo.py": """
                import psycopg

                TOP = "SELECT id, email FROM customers ORDER BY id LIMIT %s"

                def run(conn, table, status):
                    cur = conn.cursor()
                    cur.execute("UPDATE orders SET status = %s WHERE id = %s", (status, 1))
                    cur.execute(TOP, (10,))
                    cur.execute(f"SELECT * FROM {table}")
                    cur.execute("SELECT * FROM orders WHERE status = '%s'" % status)
                    cur.execute("DELETE FROM " + "sessions")
                    cur.execute("SELECT * FROM orders WHERE (((")
            """,
        },
    )
    got = summary(result)
    assert ("orders", "table", "write", "exact") in got
    assert ("customers", "table", "read", "exact") in got
    assert ("(dynamic table name)", "table", "unknown", "uncertain") in got
    assert ("orders", "table", "read", "inferred") in got  # %-formatted values
    assert ("sessions", "table", "delete", "exact") in got  # constant concatenation
    assert ("(unparsed SQL)", "table", "unknown", "uncertain") in got
    write = facts(result, name="orders", op="write")[0]
    assert write.location.symbol == "run"
    assert write.query and write.query_sha256 and write.dialect == "postgres"
    assert facts(result, name="customers")[0].target.fields == ["id", "email"]
    assert "via constant TOP" in facts(result, name="customers")[0].reason


def test_sqlalchemy_models_and_queries_across_files(tmp_path: Path) -> None:
    result = scan(
        tmp_path,
        {
            "models.py": """
                from sqlalchemy import Column, Integer, MetaData, String, Table
                from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
                from sqlmodel import Field, SQLModel

                class Base(DeclarativeBase):
                    pass

                class Customer(Base):
                    __tablename__ = "customers"
                    id: Mapped[int] = mapped_column(primary_key=True)
                    email = Column(String)

                class Hero(SQLModel, table=True):
                    id: int = Field(primary_key=True)

                audit = Table("audit_log", MetaData(), Column("id", Integer))
            """,
            "service.py": """
                from sqlalchemy import delete, select, text
                from models import Customer, Hero

                def go(session):
                    session.execute(select(Customer).where(Customer.email == "x"))
                    session.add(Customer(email="y"))
                    session.execute(delete(Hero))
                    session.query(Customer).filter_by(id=1).first()
                    session.execute(text("SELECT count(*) FROM customers"))
            """,
        },
    )
    got = summary(result)
    assert ("customers", "table", "maps", "exact") in got
    assert ("hero", "table", "maps", "inferred") in got
    assert ("audit_log", "table", "maps", "exact") in got
    assert ("customers", "table", "read", "inferred") in got
    assert ("customers", "table", "write", "inferred") in got
    assert ("hero", "table", "delete", "inferred") in got
    assert ("customers", "table", "read", "exact") in got  # text()
    assert {"Customer", "Hero"} <= component_names(result, "orm_model")
    customer = next(c for c in result.components if c.name == "Customer")
    assert customer.attributes["fields"] == ["id", "email"]


def test_unknown_models_strict_vs_heuristic(tmp_path: Path) -> None:
    result = scan(
        tmp_path,
        {
            "x.py": """
                from sqlalchemy import select
                from django.db import models

                def go(session):
                    session.execute(select(Missing))
                    Thing.objects.filter(a=1)
            """
        },
    )
    assert ("Missing", "model", "read", "uncertain") in summary(result)
    assert not facts(result, name="Thing")  # no definition, no evidence: dropped


def test_django_models_queries_urls_and_migrations(tmp_path: Path) -> None:
    result = scan(
        tmp_path,
        {
            "shop/models.py": """
                from django.db import models

                class Base(models.Model):
                    class Meta:
                        abstract = True

                class Product(Base):
                    name = models.CharField(max_length=10)
                    category = models.ForeignKey("Category", on_delete=models.CASCADE)

                class Category(models.Model):
                    title = models.CharField(max_length=10)
                    class Meta:
                        db_table = "catalog_categories"
            """,
            "shop/views.py": """
                from django.http import JsonResponse
                from shop.models import Product

                def products(request):
                    Product.objects.filter(name="x").exclude(name="y").count()
                    Product.objects.filter(name="x").delete()
                    return JsonResponse({})
            """,
            "shop/urls.py": """
                from django.urls import path
                from shop import views

                urlpatterns = [path("products/", views.products)]
            """,
            "shop/migrations/0002_category.py": """
                from django.db import migrations, models

                class Migration(migrations.Migration):
                    operations = [
                        migrations.AddField(model_name="product", name="sku", field=models.CharField(max_length=5)),
                    ]
            """,
        },
    )
    got = summary(result)
    assert ("shop_product", "table", "maps", "inferred") in got
    assert ("catalog_categories", "table", "maps", "exact") in got
    assert "Base" not in component_names(result, "orm_model")
    assert ("shop_product", "table", "read", "inferred") in got
    assert ("shop_product", "table", "delete", "inferred") in got
    product = next(c for c in result.components if c.name == "Product")
    assert "category_id" in product.attributes["fields"]
    assert "ANY /products/" in component_names(result, "endpoint")
    assert [m.tool for m in result.migrations] == ["django"]


def test_mongo_redis_and_mongoengine(tmp_path: Path) -> None:
    result = scan(
        tmp_path,
        {
            "store.py": """
                import redis
                from mongoengine import Document, StringField
                from pymongo import MongoClient

                client = MongoClient()
                db = client["shop"]
                r = redis.Redis()

                class Review(Document):
                    text = StringField()
                    meta = {"collection": "product_reviews"}

                class AuditEntry(Document):
                    pass

                def go(user_id, key):
                    db.orders.update_one({"_id": 1, "status": "new"}, {"$set": {"status": "paid"}})
                    db.get_collection("carts").delete_many({})
                    r.set("config:theme", "dark")
                    r.hgetall(f"session:{user_id}")
                    r.get(key)
                    r.get("user:42:profile")
            """
        },
    )
    got = summary(result)
    assert ("orders", "collection", "write", "exact") in got
    assert ("carts", "collection", "delete", "exact") in got
    assert ("product_reviews", "collection", "maps", "exact") in got
    assert ("audit_entry", "collection", "maps", "inferred") in got
    assert ("config:theme", "key_pattern", "write", "exact") in got
    assert ("session:*", "key_pattern", "read", "inferred") in got
    assert ("(dynamic key)", "key_pattern", "read", "uncertain") in got
    assert ("user:*:profile", "key_pattern", "read", "inferred") in got
    assert facts(result, name="orders")[0].target.fields == ["_id", "status"]


def test_endpoints_jobs_and_connections(tmp_path: Path) -> None:
    result = scan(
        tmp_path,
        {
            "api.py": """
                import os
                import dramatiq
                from celery import Celery, shared_task
                from fastapi import APIRouter, FastAPI
                from flask import Blueprint, Flask
                from redis import Redis
                from rq import Queue
                from sqlalchemy import create_engine

                engine = create_engine(os.environ["DATABASE_URL"])
                app = FastAPI()
                router = APIRouter(prefix="/v1")
                web = Flask(__name__)
                bp = Blueprint("admin", __name__, url_prefix="/admin")
                celery = Celery("x")
                q = Queue(connection=Redis())

                @router.post("/items")
                async def create_item(): ...

                @app.api_route("/ping", methods=["GET", "HEAD"])
                def ping(): ...

                @bp.route("/users", methods=["POST"])
                def users(): ...

                @web.route("/")
                def index(): ...

                @celery.task
                def nightly(): ...

                @shared_task(name="billing.charge")
                def charge(): ...

                @dramatiq.actor
                def notify(): ...

                def enqueue():
                    q.enqueue(nightly)
            """
        },
    )
    endpoints = component_names(result, "endpoint")
    assert {"POST /v1/items", "GET HEAD /ping", "POST /admin/users", "GET /"} <= endpoints
    jobs = component_names(result, "job")
    assert {"nightly", "billing.charge", "notify"} <= jobs
    connections = [c for c in result.components if c.kind.value == "connection"]
    sources = {c.attributes.get("config_source") for c in connections}
    assert "env:DATABASE_URL" in sources


def test_alembic_migration(tmp_path: Path) -> None:
    result = scan(
        tmp_path,
        {
            "alembic/versions/abc_add.py": """
                from alembic import op
                import sqlalchemy as sa

                revision = "abc"
                down_revision = None

                def upgrade():
                    op.add_column("orders", sa.Column("note", sa.Text()))
                    op.execute("UPDATE orders SET note = ''")
                    op.drop_index("ix_x", table_name="customers")

                def downgrade():
                    op.drop_column("orders", "note")
            """
        },
    )
    assert [(m.tool, m.version) for m in result.migrations] == [("alembic", "abc")]
    got = summary(result)
    assert ("orders", "table", "ddl", "exact") in got
    assert ("orders", "table", "write", "exact") in got
    assert ("customers", "table", "ddl", "exact") in got
    migration = next(c for c in result.components if c.kind.value == "migration")
    assert all(f.component_id == migration.id for f in result.facts)


def test_driver_import_does_not_name_the_engine_of_orm_sql(tmp_path: Path) -> None:
    """Regression: a file that imports sqlite3 for one helper but runs SQLAlchemy text()
    on another connection must not attribute that SQL to SQLite."""
    result = scan(
        tmp_path,
        {
            "test_api.py": """
                import sqlite3
                from sqlalchemy import text

                def make_fixture(path):
                    sqlite3.connect(path).execute("CREATE TABLE t (x int)")

                async def check(conn):
                    await conn.execute(text("SELECT details FROM audit_events"))
            """,
            "only_driver.py": """
                import sqlite3

                def load(conn):
                    conn.execute("SELECT id FROM notes")
            """,
        },
    )
    assert facts(result, name="audit_events")[0].target.engine is None
    assert facts(result, name="notes")[0].target.engine == "sqlite"  # unambiguous: kept


def test_sqlalchemy_statement_chain_and_alembic_columns(tmp_path: Path) -> None:
    result = scan(
        tmp_path,
        {
            "app/models.py": """
                from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

                class Base(DeclarativeBase):
                    pass

                class Order(Base):
                    __tablename__ = "orders"
                    id: Mapped[int] = mapped_column(primary_key=True)
                    status: Mapped[str]
            """,
            "app/jobs.py": """
                from sqlalchemy import update, select
                from app.models import Order

                def expire(session, cutoff):
                    session.execute(
                        update(Order).where(Order.status == "pending", Order.id > cutoff)
                        .values(status="expired")
                    )
                    return session.scalars(select(Order).order_by(Order.id)).all()
            """,
            "migrations/versions/0001_init.py": """
                import sqlalchemy as sa
                from alembic import op

                revision = "0001"
                down_revision = None

                def upgrade():
                    op.create_table(
                        "orders",
                        sa.Column("id", sa.Integer, primary_key=True),
                        sa.Column("status", sa.String(20)),
                    )
                    op.create_index("ix_orders_status", "orders", ["status"])
            """,
        },
    )
    write = facts(result, name="orders", op="write", path="app/jobs.py")
    assert len(write) == 1 and write[0].target.fields == ["status", "id"]
    assert write[0].certainty.value == "inferred"
    read = facts(result, name="orders", op="read", path="app/jobs.py")
    assert read[0].target.fields == ["id"]
    ddl = facts(result, name="orders", op="ddl")
    assert sorted(f.target.fields for f in ddl) == [["id", "status"], ["status"]]
