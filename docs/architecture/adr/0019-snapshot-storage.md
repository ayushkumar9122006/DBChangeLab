# ADR 0019: Snapshot storage in PostgreSQL (JSONB, one row per object)

- **Status:** Accepted (Phase 3, 2026-12-10)

## Decision

- `schema_snapshots` holds one row per capture: version (per connection, allocated under a
  transaction-scoped advisory lock), engine and server version, fingerprint and algorithm,
  format version, completeness, kind counts, options, canonicalization rules, warnings and
  limitations. Snapshots are immutable; they can only be deleted (maintainer and above).
- `schema_objects` holds one row per object (primary key `(snapshot_id, key)`) with `definition`,
  `details` and `statistics` as JSONB, plus `parent_key` for lazy tree browsing and a
  per-object fingerprint. Rows are inserted in batches of 2 000.
- Diff prefilters in SQL (full outer join on key, `IS DISTINCT FROM` on JSONB sections), then
  compares only candidate objects with the SDK's `diff_objects`, so large unchanged schemas
  are cheap to compare.
- Both tables use row-level security and same-organization triggers, like every tenant table.
- A snapshot stops at `max_objects` (default 200 000), is marked incomplete and says so; diffs
  against an incomplete snapshot are flagged as not comparable.

## Alternatives considered

Object storage for snapshot blobs (needs a new dependency and loses SQL prefiltering and
paging; reconsider if snapshots grow beyond what PostgreSQL handles comfortably), and one
JSONB document per snapshot (no paging or per-object queries).
