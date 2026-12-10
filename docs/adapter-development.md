# Adapter development guide

Adapters live in `connectors/` (package `dbchangelab-connectors`), one module per engine, grouped
by family (`relational/`, `document/`, `key_value/`, ...). The backend never imports a database
driver (enforced by import-linter); it only uses the SDK.

## The contract (`dbchangelab_connectors.sdk`)

| Piece | Purpose |
|---|---|
| `AdapterInfo` | id, display name, family, engine, driver package and licence, query languages |
| `ConnectionConfig` subclass | Pydantic model; its JSON Schema renders the UI form. Mark secrets with `SecretField`; use `ui(group, order)` hints. `extra="forbid"`. |
| `declared_capabilities` | `CapabilityProfile.build(cap(key, level, *limitations, conditions=...))` covering the catalogue; omitted keys become unsupported |
| `Adapter._open()` | returns a `Session`; must apply `context.host_policy.check(host, port)` (or `filesystem_policy`) before connecting |
| `Session` | `server_info()`, `ping()`, `check_permissions()`, `probe_capabilities()`, `_close()`; engine-specific guarded read methods |
| `Session._discover(builder, monitor)` | metadata discovery (optional): add objects to the `SnapshotBuilder`; call `monitor.step(fraction, message)` between phases so progress, cancellation and deadlines work. `Session.discover()` wraps it and enforces the object limit |
| `canonicalization_rules` | human-readable rules this adapter applies when it canonicalizes metadata; stored with every snapshot |
| Errors | raise only `AdapterError` subclasses (`AuthenticationFailed`, `TlsError`, `TimeoutExceeded`, `ReadOnlyViolation`, ...), keeping native codes; never include secret values |

Rules:

- Do not pretend an engine is relational. Expose the engine's own read primitives (SQL for SQL
  engines, `find`/`aggregate` for MongoDB, commands for Redis).
- Declare limitations precisely; lower levels in `probe_capabilities()` when version, topology,
  privileges or configuration reduce them. Never raise a level above the declaration.
- Never declare a capability from a later phase (the registry refuses the adapter).
- Import the driver lazily inside methods, list it as an optional extra in
  `connectors/pyproject.toml`, and register the adapter under the `dbchangelab.adapters` entry
  point. A missing driver marks only that adapter unavailable.
- Enforce read-only on the server where the engine allows it, plus a client-side guard (see
  ADR 0016).

## Discovery rules (Phase 3)

See [ADR 0017](architecture/adr/0017-universal-metadata-model.md).

- Use the engine's own object kinds and catalog. Never invent tables for a document store or a
  key-value store.
- Put what defines an object in `definition`, what describes it (owners, comments, source text)
  in `details`, and volatile numbers in `statistics`. Statistics must never be needed to
  understand the structure.
- Objects derived from sampled data get `origin="inferred"`. Keep only structure (paths, types,
  counts); never store sampled values, and generalise names that look like data.
- When the account lacks a privilege to see some objects, keep going and add a
  `builder.limitation(...)` that says what is missing and which privilege fixes it. Never report
  a partial result as complete.
- Read the catalog in one consistent snapshot when the engine allows it; otherwise add a
  limitation saying so.

## Proving it

A connector is complete only when the shared conformance suite passes against a real instance:

1. Add the engine's containers (versions you claim) to `connectors/tests/containers/compose.yml`
   with a read-only account and a 25-row dataset.
2. Add a `Target` in `connectors/tests/conformance/targets.py` (read-only and admin credentials,
   TLS overrides, engine-specific read/write/slow operations) and an engine-trait check in
   `test_engine_traits.py`.
3. For discovery, add the engine's seed, expected objects, a reversible schema mutation and the
   privileged/inferred object maps to `tests/conformance/discovery_fixtures.py`.
4. Run:

```bash
connectors/tests/containers/gen-certs.sh
```

```bash
docker compose -f connectors/tests/containers/compose.yml up -d --wait
```

```bash
cd connectors && uv run pytest tests/conformance && uv run python scripts/conformance_report.py
```

The report script regenerates `docs/database-support-matrix.md` and the packaged
`data/verified.json` from the evidence. Mocked tests are not evidence and never update either.
