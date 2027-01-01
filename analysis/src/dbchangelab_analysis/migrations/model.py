"""Change operations extracted from a migration.

Operations carry object names, types and flags only: never SQL text, default values or other
literals, so they can be stored under the same privacy rule as scan results.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, Field


class OpKind(StrEnum):
    CREATE_TABLE = "create_table"
    DROP_TABLE = "drop_table"
    RENAME_TABLE = "rename_table"
    TRUNCATE_TABLE = "truncate_table"
    REBUILD_TABLE = "rebuild_table"
    ADD_COLUMN = "add_column"
    DROP_COLUMN = "drop_column"
    RENAME_COLUMN = "rename_column"
    ALTER_COLUMN_TYPE = "alter_column_type"
    ALTER_COLUMN = "alter_column"  # full redefinition (MySQL MODIFY/CHANGE, Django AlterField)
    SET_NOT_NULL = "set_not_null"
    DROP_NOT_NULL = "drop_not_null"
    SET_DEFAULT = "set_default"
    DROP_DEFAULT = "drop_default"
    CREATE_INDEX = "create_index"
    DROP_INDEX = "drop_index"
    ADD_CONSTRAINT = "add_constraint"
    DROP_CONSTRAINT = "drop_constraint"
    VALIDATE_CONSTRAINT = "validate_constraint"
    CREATE_OBJECT = "create_object"  # view, type, schema, sequence, extension ...
    ALTER_OBJECT = "alter_object"
    DROP_OBJECT = "drop_object"
    DATA_INSERT = "data_insert"
    DATA_UPDATE = "data_update"
    DATA_DELETE = "data_delete"
    TRANSACTION = "transaction"  # BEGIN / COMMIT written in the script
    SESSION = "session"  # SET lock_timeout and similar
    METADATA = "metadata"  # comments, grants
    OPAQUE = "opaque"  # something this analyser cannot interpret


ConstraintKind = Literal["primary_key", "unique", "foreign_key", "check", "exclusion", "unknown"]
DefaultKind = Literal["null", "constant", "volatile", "expression"]


class MigrationOperation(BaseModel):
    kind: OpKind
    line: int = Field(1, ge=1)
    table: str | None = None
    column: str | None = None
    new_name: str | None = None
    name: str | None = Field(None, description="Index, constraint or other object name")
    object_type: str | None = None
    type: str | None = Field(None, description="Column type as written")
    type_mysql: str | None = Field(
        None, description="Type on MySQL and MariaDB, where the framework picks another one there"
    )
    nullable: bool | None = None
    default: DefaultKind | None = Field(
        None, description="Kind of server default; the value is never kept"
    )
    generated: Literal["serial", "identity", "stored", "virtual", "auto_increment"] | None = None
    columns: list[str] = Field(default_factory=list)
    ref_table: str | None = None
    constraint: ConstraintKind | None = None
    unique: bool = False
    concurrently: bool = False
    not_valid: bool = False
    using_index: bool = False
    using_expression: bool = False
    if_exists: bool = False
    cascade: bool = False
    has_where: bool | None = None
    algorithm: str | None = None
    lock: str | None = None
    in_transaction: bool | None = None
    conditional: bool = Field(False, description="Runs only on some paths of the migration code")
    inferred: bool = Field(False, description="Names were derived by convention")
    note: str | None = None


class Script(BaseModel):
    operations: list[MigrationOperation] = Field(default_factory=list)
    revision: str | None = None
    parents: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)
