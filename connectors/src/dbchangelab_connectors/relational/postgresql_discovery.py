"""PostgreSQL metadata discovery from ``pg_catalog``.

Everything is read in one ``REPEATABLE READ READ ONLY`` transaction, so the snapshot is
consistent. The server's own ``format_type`` and ``pg_get_*def`` functions render types
and definitions, which is PostgreSQL's canonical form.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from typing import Any

from dbchangelab_connectors.sdk.metadata import (
    DiscoveryMonitor,
    SchemaObject,
    SnapshotBuilder,
    clip_text,
)

Fetch = Callable[[str, dict[str, Any] | None], list[dict[str, Any]]]

CANONICALIZATION = (
    "Identifiers are kept exactly as stored in the catalog (case-sensitive, unquoted).",
    "Types are rendered with format_type(); indexes, constraints, triggers, policies, "
    "defaults and partition bounds with the server's pg_get_*def/pg_get_expr functions.",
    "Column positions are logical: dropped columns are skipped.",
    "Routine and view source is fingerprinted by SHA-256; the text is kept in details.",
    "Objects that belong to an extension are represented by the extension only; objects "
    "the server creates implicitly (e.g. multirange constructors) are omitted.",
    "Owners, comments, tablespaces and the database name are details, not structure.",
    "Role lists of policies are sorted.",
)

RELKINDS = {
    "r": "table",
    "p": "partitioned_table",
    "v": "view",
    "m": "materialized_view",
    "f": "foreign_table",
}
CONSTRAINT_KINDS = {
    "p": "primary_key",
    "u": "unique_constraint",
    "f": "foreign_key",
    "c": "check_constraint",
    "x": "exclusion_constraint",
    "t": "constraint_trigger",
    "n": "not_null_constraint",
}
FK_ACTIONS = {
    "a": "no action",
    "r": "restrict",
    "c": "cascade",
    "n": "set null",
    "d": "set default",
}
FK_MATCH = {"f": "full", "p": "partial", "s": "simple"}
ROUTINE_KINDS = {"f": "function", "p": "procedure", "a": "aggregate", "w": "window_function"}
VOLATILITY = {"i": "immutable", "s": "stable", "v": "volatile"}
PARALLEL = {"s": "safe", "r": "restricted", "u": "unsafe"}
TRIGGER_ENABLED = {"O": "origin", "D": "disabled", "R": "replica", "A": "always"}
POLICY_CMD = {"r": "select", "a": "insert", "w": "update", "d": "delete", "*": "all"}

NOT_EXTENSION_MEMBER = """not exists (
  select 1 from pg_catalog.pg_depend d
  where d.classid = '{catalog}'::regclass and d.objid = {oid} and d.deptype = 'e')"""


def _ext(catalog: str, oid: str) -> str:
    return NOT_EXTENSION_MEMBER.format(catalog=catalog, oid=oid)


def _source(text: str | None) -> tuple[dict[str, Any], dict[str, Any]]:
    """(definition part, details part) for source text."""
    if text is None:
        return {"source_sha256": None}, {}
    digest = hashlib.sha256(text.encode()).hexdigest()
    clipped, extra = clip_text(text)
    extra.pop("source_sha256", None)
    return {"source_sha256": digest}, {"source": clipped, **extra}


def discover_postgres(
    fetch: Fetch, builder: SnapshotBuilder, monitor: DiscoveryMonitor
) -> dict[str, Any]:
    opts = builder.options
    db = fetch(
        "select current_database() as name, pg_encoding_to_char(d.encoding) as encoding, "
        "d.datcollate as collate, d.datctype as ctype, pg_get_userbyid(d.datdba) as owner "
        "from pg_catalog.pg_database d where d.datname = current_database()",
        None,
    )[0]
    builder.scope = {"database": db["name"]}
    builder.add(
        "database",
        ["database"],
        definition={"encoding": db["encoding"], "collate": db["collate"], "ctype": db["ctype"]},
        details={"name": db["name"], "owner": db["owner"]},
    )

    monitor.step(0.05, "Reading schemas")
    schemas: dict[str, SchemaObject] = {}
    for row in fetch(
        "select n.nspname, pg_get_userbyid(n.nspowner) as owner, "
        "obj_description(n.oid, 'pg_namespace') as comment "
        "from pg_catalog.pg_namespace n "
        "where n.nspname !~ '^pg_(toast|temp_|toast_temp_)' "
        f"and {_ext('pg_namespace', 'n.oid')} order by 1",
        None,
    ):
        name = row["nspname"]
        system = name.startswith("pg_") or name == "information_schema"
        if not opts.wants_namespace(name, system=system):
            continue
        schemas[name] = builder.add(
            "schema", [name], details={"owner": row["owner"], "comment": row["comment"]}
        )
    nsp = {"nsp": list(schemas)}

    monitor.step(0.1, "Reading extensions")
    for row in fetch(
        "select e.extname, e.extversion, n.nspname from pg_catalog.pg_extension e "
        "join pg_catalog.pg_namespace n on n.oid = e.extnamespace order by 1",
        None,
    ):
        builder.add(
            "extension",
            [row["extname"]],
            definition={"version": row["extversion"], "schema": row["nspname"]},
        )

    monitor.step(0.15, "Reading types")
    _types(fetch, builder, schemas, nsp)

    monitor.step(0.25, "Reading tables and views")
    relations: dict[int, SchemaObject] = {}
    for row in fetch(
        f"""
select c.oid, n.nspname, c.relname, c.relkind, c.relpersistence, c.relispartition,
       c.relrowsecurity, c.relforcerowsecurity, c.reloptions,
       pg_get_userbyid(c.relowner) as owner, obj_description(c.oid, 'pg_class') as comment,
       ts.spcname as tablespace, am.amname as access_method,
       case when c.relkind = 'p' then pg_get_partkeydef(c.oid) end as partition_key,
       case when c.relispartition then pg_get_expr(c.relpartbound, c.oid) end as partition_bound,
       array(select pn.nspname || '.' || pc.relname from pg_catalog.pg_inherits i
             join pg_catalog.pg_class pc on pc.oid = i.inhparent
             join pg_catalog.pg_namespace pn on pn.oid = pc.relnamespace
             where i.inhrelid = c.oid order by i.inhseqno) as inherits,
       case when c.relkind in ('v', 'm') then pg_get_viewdef(c.oid, true) end as view_query,
       (select s.srvname from pg_catalog.pg_foreign_table ft
          join pg_catalog.pg_foreign_server s on s.oid = ft.ftserver
          where ft.ftrelid = c.oid) as foreign_server,
       case when c.reltuples >= 0 then c.reltuples::bigint end as estimated_rows,
       case when c.relkind in ('r', 'm', 'p') then pg_total_relation_size(c.oid) end
         as total_bytes
from pg_catalog.pg_class c join pg_catalog.pg_namespace n on n.oid = c.relnamespace
left join pg_catalog.pg_tablespace ts on ts.oid = c.reltablespace
left join pg_catalog.pg_am am on am.oid = c.relam
where c.relkind in ('r', 'p', 'v', 'm', 'f') and n.nspname = any(%(nsp)s)
  and {_ext("pg_class", "c.oid")}
order by n.nspname, c.relname""",
        nsp,
    ):
        kind = RELKINDS[row["relkind"]]
        definition: dict[str, Any] = {
            "persistence": {"p": "permanent", "u": "unlogged", "t": "temporary"}.get(
                row["relpersistence"], row["relpersistence"]
            ),
            "row_level_security": row["relrowsecurity"],
            "force_row_level_security": row["relforcerowsecurity"],
            "options": sorted(row["reloptions"] or []),
            "access_method": row["access_method"],
            "inherits": list(row["inherits"] or []),
        }
        details: dict[str, Any] = {
            "owner": row["owner"],
            "comment": row["comment"],
            "tablespace": row["tablespace"],
        }
        if row["partition_key"]:
            definition["partition_key"] = row["partition_key"]
        if row["relispartition"]:
            definition["partition_bound"] = row["partition_bound"]
        if row["foreign_server"]:
            definition["foreign_server"] = row["foreign_server"]
        if kind in ("view", "materialized_view"):
            src_def, src_details = _source(row["view_query"])
            definition.update(src_def)
            if opts.include_source:
                details.update(src_details)
        relations[row["oid"]] = builder.add(
            kind,
            [row["nspname"], row["relname"]],
            parent=schemas[row["nspname"]],
            definition=definition,
            details=details,
            statistics={"estimated_rows": row["estimated_rows"], "total_bytes": row["total_bytes"]},
        )

    monitor.step(0.4, "Reading columns")
    position: dict[int, int] = {}
    for row in fetch(
        f"""
select a.attrelid, n.nspname, c.relname, a.attname,
       format_type(a.atttypid, a.atttypmod) as data_type, a.attnotnull,
       pg_get_expr(ad.adbin, ad.adrelid) as default_expr, a.attidentity, a.attgenerated,
       case when a.attcollation <> t.typcollation then co.collname end as collation,
       col_description(c.oid, a.attnum) as comment
from pg_catalog.pg_attribute a
join pg_catalog.pg_class c on c.oid = a.attrelid
join pg_catalog.pg_namespace n on n.oid = c.relnamespace
join pg_catalog.pg_type t on t.oid = a.atttypid
left join pg_catalog.pg_attrdef ad on ad.adrelid = a.attrelid and ad.adnum = a.attnum
left join pg_catalog.pg_collation co on co.oid = a.attcollation
where a.attnum > 0 and not a.attisdropped and c.relkind in ('r', 'p', 'v', 'm', 'f')
  and n.nspname = any(%(nsp)s) and {_ext("pg_class", "c.oid")}
order by a.attrelid, a.attnum""",
        nsp,
    ):
        parent = relations.get(row["attrelid"])
        if parent is None:
            continue
        position[row["attrelid"]] = position.get(row["attrelid"], 0) + 1
        definition = {
            "position": position[row["attrelid"]],
            "data_type": row["data_type"],
            "nullable": not row["attnotnull"],
            "default": row["default_expr"] if not row["attgenerated"] else None,
            "identity": {"a": "always", "d": "by default"}.get(row["attidentity"]),
            "generated": (
                {"expression": row["default_expr"], "stored": True}
                if row["attgenerated"] == "s"
                else None
            ),
            "collation": row["collation"],
        }
        builder.add(
            "column",
            [row["nspname"], row["relname"], row["attname"]],
            parent=parent,
            definition=definition,
            details={"comment": row["comment"]},
        )

    monitor.step(0.55, "Reading indexes")
    for row in fetch(
        """
select i.indrelid, n.nspname, tc.relname as table_name, ic.relname as index_name,
       pg_get_indexdef(i.indexrelid) as definition, i.indisunique, i.indisprimary,
       i.indisexclusion, i.indimmediate, i.indisvalid, am.amname,
       pg_get_expr(i.indpred, i.indrelid) as predicate,
       array(select pg_get_indexdef(i.indexrelid, k, true)
             from generate_series(1, i.indnkeyatts) k order by k) as key_columns,
       array(select pg_get_indexdef(i.indexrelid, k, true)
             from generate_series(i.indnkeyatts + 1, i.indnatts) k order by k) as include_columns,
       obj_description(ic.oid, 'pg_class') as comment, ts.spcname as tablespace,
       pg_relation_size(ic.oid) as bytes
from pg_catalog.pg_index i
join pg_catalog.pg_class ic on ic.oid = i.indexrelid
join pg_catalog.pg_class tc on tc.oid = i.indrelid
join pg_catalog.pg_namespace n on n.oid = tc.relnamespace
join pg_catalog.pg_am am on am.oid = ic.relam
left join pg_catalog.pg_tablespace ts on ts.oid = ic.reltablespace
where n.nspname = any(%(nsp)s)
order by n.nspname, tc.relname, ic.relname""",
        nsp,
    ):
        parent = relations.get(row["indrelid"])
        if parent is None:
            continue
        builder.add(
            "index",
            [row["nspname"], row["table_name"], row["index_name"]],
            parent=parent,
            definition={
                "definition": row["definition"],
                "method": row["amname"],
                "unique": row["indisunique"],
                "primary": row["indisprimary"],
                "exclusion": row["indisexclusion"],
                "immediate": row["indimmediate"],
                "columns": list(row["key_columns"]),
                "include": list(row["include_columns"]),
                "predicate": row["predicate"],
            },
            details={
                "valid": row["indisvalid"],
                "comment": row["comment"],
                "tablespace": row["tablespace"],
            },
            statistics={"bytes": row["bytes"]},
        )

    monitor.step(0.65, "Reading constraints")
    for row in fetch(
        """
select con.conrelid, n.nspname, c.relname, con.conname, con.contype,
       pg_get_constraintdef(con.oid, true) as definition, con.condeferrable, con.condeferred,
       con.convalidated, con.confupdtype, con.confdeltype, con.confmatchtype,
       array(select a.attname from unnest(con.conkey) with ordinality k(attnum, ord)
             join pg_catalog.pg_attribute a on a.attrelid = con.conrelid and a.attnum = k.attnum
             order by k.ord) as columns,
       fn.nspname as ref_schema, fc.relname as ref_table,
       array(select a.attname from unnest(con.confkey) with ordinality k(attnum, ord)
             join pg_catalog.pg_attribute a on a.attrelid = con.confrelid and a.attnum = k.attnum
             order by k.ord) as ref_columns,
       obj_description(con.oid, 'pg_constraint') as comment
from pg_catalog.pg_constraint con
join pg_catalog.pg_class c on c.oid = con.conrelid
join pg_catalog.pg_namespace n on n.oid = c.relnamespace
left join pg_catalog.pg_class fc on fc.oid = con.confrelid
left join pg_catalog.pg_namespace fn on fn.oid = fc.relnamespace
where n.nspname = any(%(nsp)s)
order by n.nspname, c.relname, con.conname""",
        nsp,
    ):
        parent = relations.get(row["conrelid"])
        if parent is None:
            continue
        kind = CONSTRAINT_KINDS.get(row["contype"], "constraint")
        definition = {
            "definition": row["definition"],
            "columns": list(row["columns"] or []),
            "deferrable": row["condeferrable"],
            "initially_deferred": row["condeferred"],
        }
        if kind == "foreign_key":
            definition.update(
                references={
                    "schema": row["ref_schema"],
                    "table": row["ref_table"],
                    "columns": list(row["ref_columns"] or []),
                },
                on_update=FK_ACTIONS.get(row["confupdtype"]),
                on_delete=FK_ACTIONS.get(row["confdeltype"]),
                match=FK_MATCH.get(row["confmatchtype"]),
            )
        builder.add(
            kind,
            [row["nspname"], row["relname"], row["conname"]],
            parent=parent,
            definition=definition,
            details={"validated": row["convalidated"], "comment": row["comment"]},
        )

    monitor.step(0.72, "Reading sequences")
    for row in fetch(
        f"""
select n.nspname, c.relname, format_type(s.seqtypid, null) as data_type, s.seqstart,
       s.seqincrement, s.seqmin, s.seqmax, s.seqcache, s.seqcycle,
       (select dn.nspname || '.' || dc.relname || '.' || da.attname
          from pg_catalog.pg_depend d
          join pg_catalog.pg_class dc on dc.oid = d.refobjid
          join pg_catalog.pg_namespace dn on dn.oid = dc.relnamespace
          join pg_catalog.pg_attribute da on da.attrelid = d.refobjid
            and da.attnum = d.refobjsubid
          where d.classid = 'pg_class'::regclass and d.objid = c.oid
            and d.deptype in ('a', 'i') limit 1) as owned_by,
       exists (select 1 from pg_catalog.pg_depend d where d.classid = 'pg_class'::regclass
               and d.objid = c.oid and d.deptype = 'i') as identity,
       pg_get_userbyid(c.relowner) as owner,
       case when has_sequence_privilege(c.oid, 'SELECT')
            then pg_sequence_last_value(c.oid) end as last_value
from pg_catalog.pg_sequence s
join pg_catalog.pg_class c on c.oid = s.seqrelid
join pg_catalog.pg_namespace n on n.oid = c.relnamespace
where n.nspname = any(%(nsp)s) and {_ext("pg_class", "c.oid")}
order by 1, 2""",
        nsp,
    ):
        builder.add(
            "sequence",
            [row["nspname"], row["relname"]],
            parent=schemas[row["nspname"]],
            definition={
                "data_type": row["data_type"],
                "start": row["seqstart"],
                "increment": row["seqincrement"],
                "min": row["seqmin"],
                "max": row["seqmax"],
                "cache": row["seqcache"],
                "cycle": row["seqcycle"],
                "owned_by": row["owned_by"],
                "identity": row["identity"],
            },
            details={"owner": row["owner"]},
            statistics={"last_value": row["last_value"]},
        )

    monitor.step(0.8, "Reading routines")
    for row in fetch(
        f"""
select n.nspname, p.proname, pg_get_function_identity_arguments(p.oid) as args, p.prokind,
       pg_get_function_result(p.oid) as result, l.lanname, p.provolatile, p.proisstrict,
       p.prosecdef, p.proparallel, p.proleakproof, p.proconfig,
       case when p.prokind <> 'a' then pg_get_functiondef(p.oid) end as source,
       ag.aggtransfn::regproc::text as agg_transition, ag.aggfinalfn::regproc::text as agg_final,
       format_type(ag.aggtranstype, null) as agg_state_type,
       pg_get_userbyid(p.proowner) as owner, obj_description(p.oid, 'pg_proc') as comment
from pg_catalog.pg_proc p
join pg_catalog.pg_namespace n on n.oid = p.pronamespace
join pg_catalog.pg_language l on l.oid = p.prolang
left join pg_catalog.pg_aggregate ag on ag.aggfnoid = p.oid
where n.nspname = any(%(nsp)s) and {_ext("pg_proc", "p.oid")}
  and not exists (
    select 1 from pg_catalog.pg_depend d
    where d.classid = 'pg_proc'::regclass and d.objid = p.oid and d.deptype = 'i')
order by 1, 2, 3""",
        nsp,
    ):
        kind = ROUTINE_KINDS.get(row["prokind"], "routine")
        definition = {
            "arguments": row["args"],
            "result": row["result"],
            "language": row["lanname"],
            "volatility": VOLATILITY.get(row["provolatile"]),
            "strict": row["proisstrict"],
            "security_definer": row["prosecdef"],
            "parallel": PARALLEL.get(row["proparallel"]),
            "leakproof": row["proleakproof"],
            "settings": sorted(row["proconfig"] or []),
        }
        details = {"owner": row["owner"], "comment": row["comment"]}
        if kind == "aggregate":
            definition.update(
                transition_function=row["agg_transition"],
                final_function=None if row["agg_final"] == "-" else row["agg_final"],
                state_type=row["agg_state_type"],
            )
        else:
            src_def, src_details = _source(row["source"])
            definition.update(src_def)
            if opts.include_source:
                details.update(src_details)
        builder.add(
            kind,
            [row["nspname"], f"{row['proname']}({row['args']})"],
            parent=schemas[row["nspname"]],
            definition=definition,
            details=details,
        )

    monitor.step(0.88, "Reading triggers and policies")
    for row in fetch(
        """
select t.tgrelid, n.nspname, c.relname, t.tgname, pg_get_triggerdef(t.oid, true) as definition,
       t.tgenabled
from pg_catalog.pg_trigger t
join pg_catalog.pg_class c on c.oid = t.tgrelid
join pg_catalog.pg_namespace n on n.oid = c.relnamespace
where not t.tgisinternal and n.nspname = any(%(nsp)s)
order by 2, 3, 4""",
        nsp,
    ):
        parent = relations.get(row["tgrelid"])
        if parent is None:
            continue
        builder.add(
            "trigger",
            [row["nspname"], row["relname"], row["tgname"]],
            parent=parent,
            definition={
                "definition": row["definition"],
                "enabled": TRIGGER_ENABLED.get(row["tgenabled"], row["tgenabled"]),
            },
        )
    for row in fetch(
        """
select pol.polrelid, n.nspname, c.relname, pol.polname, pol.polcmd, pol.polpermissive,
       array(select case when r = 0 then 'public' else pg_get_userbyid(r) end
             from unnest(pol.polroles) r order by 1) as roles,
       pg_get_expr(pol.polqual, pol.polrelid) as using_expr,
       pg_get_expr(pol.polwithcheck, pol.polrelid) as check_expr
from pg_catalog.pg_policy pol
join pg_catalog.pg_class c on c.oid = pol.polrelid
join pg_catalog.pg_namespace n on n.oid = c.relnamespace
where n.nspname = any(%(nsp)s)
order by 2, 3, 4""",
        nsp,
    ):
        parent = relations.get(row["polrelid"])
        if parent is None:
            continue
        builder.add(
            "policy",
            [row["nspname"], row["relname"], row["polname"]],
            parent=parent,
            definition={
                "command": POLICY_CMD.get(row["polcmd"], row["polcmd"]),
                "permissive": row["polpermissive"],
                "roles": list(row["roles"]),
                "using": row["using_expr"],
                "with_check": row["check_expr"],
            },
        )
    for row in fetch(
        """
select e.evtname, e.evtevent, e.evtfoid::regproc::text as function, e.evtenabled,
       coalesce(array(select unnest(e.evttags) order by 1), '{}') as tags
from pg_catalog.pg_event_trigger e order by 1""",
        None,
    ):
        builder.add(
            "event_trigger",
            [row["evtname"]],
            definition={
                "event": row["evtevent"],
                "function": row["function"],
                "enabled": TRIGGER_ENABLED.get(row["evtenabled"], row["evtenabled"]),
                "tags": list(row["tags"]),
            },
        )
    monitor.step(0.98, "Finalising snapshot")
    return builder.scope


def _types(
    fetch: Fetch, builder: SnapshotBuilder, schemas: dict[str, SchemaObject], nsp: dict[str, Any]
) -> None:
    for row in fetch(
        f"""
select n.nspname, t.typname, t.typtype,
       array(select e.enumlabel::text from pg_catalog.pg_enum e where e.enumtypid = t.oid
             order by e.enumsortorder) as labels,
       format_type(t.typbasetype, t.typtypmod) as base_type, t.typnotnull, t.typdefault,
       array(select con.conname || ': ' || pg_get_constraintdef(con.oid, true)
             from pg_catalog.pg_constraint con where con.contypid = t.oid
             order by con.conname) as constraints,
       array(select a.attname || ' ' || format_type(a.atttypid, a.atttypmod)
             from pg_catalog.pg_attribute a
             where t.typtype = 'c' and a.attrelid = t.typrelid and a.attnum > 0
               and not a.attisdropped order by a.attnum) as attributes,
       (select format_type(r.rngsubtype, null) from pg_catalog.pg_range r
          where r.rngtypid = t.oid) as range_subtype,
       pg_get_userbyid(t.typowner) as owner, obj_description(t.oid, 'pg_type') as comment
from pg_catalog.pg_type t
join pg_catalog.pg_namespace n on n.oid = t.typnamespace
left join pg_catalog.pg_class c on c.oid = t.typrelid
where n.nspname = any(%(nsp)s) and t.typtype in ('e', 'd', 'c', 'r')
  and (t.typtype <> 'c' or c.relkind = 'c') and {_ext("pg_type", "t.oid")}
order by 1, 2""",
        nsp,
    ):
        tt = row["typtype"]
        if tt == "e":
            kind, definition = "enum", {"labels": list(row["labels"])}
        elif tt == "d":
            kind = "domain"
            definition = {
                "base_type": row["base_type"],
                "not_null": row["typnotnull"],
                "default": row["typdefault"],
                "constraints": list(row["constraints"]),
            }
        elif tt == "c":
            kind, definition = "composite_type", {"attributes": list(row["attributes"])}
        else:
            kind, definition = "range_type", {"subtype": row["range_subtype"]}
        builder.add(
            kind,
            [row["nspname"], row["typname"]],
            parent=schemas[row["nspname"]],
            definition=definition,
            details={"owner": row["owner"], "comment": row["comment"]},
        )
