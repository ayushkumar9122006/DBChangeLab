"""Migration parsing: statements and migration code into change operations."""

from __future__ import annotations

from typing import Any

from dbchangelab_analysis.migrations import (
    order_migrations,
    parse_python_migration,
    parse_sql_script,
)


def ops(sql: str) -> list[dict[str, Any]]:
    return [
        o.model_dump(exclude_defaults=True, exclude={"line"})
        for o in parse_sql_script(sql).operations
    ]


def kinds(sql: str) -> list[str]:
    return [o.kind.value for o in parse_sql_script(sql).operations]


def test_postgresql_alter_table_actions() -> None:
    found = ops(
        """
        ALTER TABLE ONLY public."Orders"
          ADD COLUMN note text NOT NULL DEFAULT 'a; secret, value',
          ADD COLUMN ref uuid DEFAULT gen_random_uuid(),
          ALTER COLUMN total TYPE numeric(14, 2) USING total::numeric,
          ALTER COLUMN status SET NOT NULL,
          DROP COLUMN IF EXISTS legacy CASCADE;
        """
    )
    assert [o["kind"] for o in found] == [
        "add_column", "add_column", "alter_column_type", "set_not_null", "drop_column",
    ]  # fmt: skip
    assert found[0] == {
        "kind": "add_column", "table": "public.Orders", "column": "note", "type": "text",
        "nullable": False, "default": "constant",
    }  # fmt: skip
    assert found[1]["default"] == "volatile" and found[1]["nullable"] is True
    assert found[2]["type"] == "numeric(14,2)" and found[2]["using_expression"]
    assert found[4]["cascade"] and found[4]["if_exists"]
    # Default values are never kept.
    assert "secret" not in str(found)


def test_indexes_constraints_and_renames() -> None:
    found = ops(
        "CREATE UNIQUE INDEX CONCURRENTLY IF NOT EXISTS i ON ONLY orders USING btree (a, b DESC);"
        "DROP INDEX CONCURRENTLY IF EXISTS public.i;"
        "ALTER TABLE t ADD CONSTRAINT fk FOREIGN KEY (a) REFERENCES u (id) NOT VALID;"
        "ALTER TABLE t ADD CONSTRAINT pk PRIMARY KEY USING INDEX i;"
        "ALTER TABLE t VALIDATE CONSTRAINT fk;"
        "ALTER TABLE t RENAME COLUMN a TO b;"
        "ALTER TABLE t RENAME TO u;"
    )
    assert found[0]["concurrently"] and found[0]["unique"] and found[0]["columns"] == ["a", "b"]
    assert found[1] == {"kind": "drop_index", "name": "public.i", "concurrently": True,
                        "if_exists": True}  # fmt: skip
    assert found[2]["constraint"] == "foreign_key" and found[2]["not_valid"]
    assert found[2]["ref_table"] == "u" and found[2]["columns"] == ["a"]
    assert found[3]["using_index"] and found[3]["constraint"] == "primary_key"
    assert [o["kind"] for o in found[4:]] == [
        "validate_constraint", "rename_column", "rename_table",
    ]  # fmt: skip


def test_mysql_forms() -> None:
    found = ops(
        "ALTER TABLE `shop`.`orders` MODIFY COLUMN status varchar(40) NOT NULL, "
        "ALGORITHM=COPY, LOCK=SHARED;"
        "ALTER TABLE t CHANGE a b int NULL;"
        "ALTER TABLE t ADD INDEX ix (a(10)), ADD UNIQUE KEY uk (b), DROP FOREIGN KEY f;"
        "RENAME TABLE a TO b, c TO d;"
    )
    assert found[0]["kind"] == "alter_column" and found[0]["table"] == "shop.orders"
    assert (found[0]["algorithm"], found[0]["lock"]) == ("COPY", "SHARED")
    assert [o["kind"] for o in found[1:3]] == ["rename_column", "alter_column"]
    assert found[3]["columns"] == ["a"] and found[4]["constraint"] == "unique"
    assert found[5]["kind"] == "drop_constraint"
    assert [o["kind"] for o in found[6:]] == ["rename_table", "rename_table"]


def test_tables_data_and_unknown_statements() -> None:
    assert kinds(
        "CREATE TABLE a (id serial PRIMARY KEY, b int REFERENCES c(id), UNIQUE (b));"
        "DROP TABLE IF EXISTS x, y CASCADE; TRUNCATE z;"
        "UPDATE a SET b = (SELECT 1 FROM c WHERE true);"
        "DELETE FROM a WHERE b = 1; BEGIN; SET lock_timeout = '2s';"
    ) == [
        "create_table", "drop_table", "drop_table", "truncate_table", "data_update",
        "data_delete", "transaction", "session",
    ]  # fmt: skip
    update = parse_sql_script("UPDATE a SET b = (SELECT 1 FROM c WHERE true)").operations[0]
    assert update.has_where is False
    # What is not understood is reported, never skipped, and no literal is quoted.
    unknown = ops(
        "DO $$ BEGIN DELETE FROM a; END $$; CREATE TRIGGER t BEFORE UPDATE ON a "
        "EXECUTE FUNCTION f(); ALTER TABLE a ATTACH PARTITION p FOR VALUES IN ('pw');"
    )
    assert [o["kind"] for o in unknown] == ["opaque", "opaque", "opaque"]
    assert "pw" not in str(unknown)


ALEMBIC = """
import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"


def backfill():
    pass


def upgrade() -> None:
    op.add_column("orders", sa.Column("channel", sa.String(16), nullable=False))
    op.alter_column("orders", "status", new_column_name="state", type_=sa.Text(), nullable=False)
    with op.batch_alter_table("customers", schema="crm") as batch:
        batch.drop_column("full_name")
    with op.get_context().autocommit_block():
        op.create_index("ix", "orders", ["channel"], postgresql_concurrently=True)
    op.execute("UPDATE orders SET channel = 'web'")
    for name in ("a", "b"):
        op.drop_column("orders", name)
    backfill()


def downgrade() -> None:
    op.drop_table("orders")
"""


def test_alembic_reads_upgrade_only() -> None:
    script = parse_python_migration(ALEMBIC, "migrations/versions/0003_x.py", "alembic")
    assert script.revision == "0003" and script.parents == ["0002"]
    found = script.operations
    assert [o.kind.value for o in found] == [
        "add_column", "alter_column_type", "set_not_null", "rename_column", "drop_column",
        "create_index", "data_update", "opaque", "opaque",
    ]  # fmt: skip
    assert found[0].type == "varchar(16)" and found[0].nullable is False
    assert found[4].table == "crm.customers"
    assert found[5].concurrently and found[5].in_transaction is False
    assert found[6].has_where is False and found[6].in_transaction is True
    assert found[7].conditional  # drop_column with a runtime name
    assert "backfill()" in (found[8].note or "")


def test_django_operations() -> None:
    source = """
from django.db import migrations, models

class Migration(migrations.Migration):
    atomic = False
    dependencies = [("shop", "0001_initial")]
    operations = [
        migrations.AddField(model_name="order", name="customer",
                            field=models.ForeignKey("shop.customer", on_delete=models.CASCADE)),
        migrations.RemoveField(model_name="order", name="legacy"),
        migrations.AlterField("order", "code", models.CharField(max_length=8, null=True)),
        migrations.RunPython(forwards),
    ]
"""
    script = parse_python_migration(source, "shop/migrations/0002_x.py", "django")
    assert script.revision == "shop.0002_x" and script.parents == ["shop.0001_initial"]
    add, drop, alter, python = script.operations
    assert (add.table, add.column, add.nullable) == ("shop_order", "customer_id", False)
    assert add.inferred and add.in_transaction is False
    assert drop.kind.value == "drop_column" and alter.type == "varchar(8)"
    assert python.kind.value == "opaque"


def test_broken_python_is_opaque() -> None:
    script = parse_python_migration("def upgrade(:", "m/versions/x.py", "alembic")
    assert [o.kind.value for o in script.operations] == ["opaque"]


def test_chains() -> None:
    chains = order_migrations(
        [
            {"tool": "alembic", "path": "m/b.py", "revision": "2", "parents": ["1"]},
            {"tool": "alembic", "path": "m/a.py", "revision": "1", "parents": []},
            {"tool": "alembic", "path": "m/c.py", "revision": "3", "parents": ["1"]},
            {"tool": "flyway", "path": "s/V10__b.sql", "version": "10"},
            {"tool": "flyway", "path": "s/V2__a.sql", "version": "2"},
        ]
    )
    alembic, flyway = chains
    assert alembic.paths == ["m/a.py", "m/b.py", "m/c.py"]
    assert alembic.heads == ["m/b.py", "m/c.py"] and "more than one head" in alembic.problems[0]
    assert flyway.paths == ["s/V2__a.sql", "s/V10__b.sql"] and not flyway.problems
