# ADR 0017: Universal metadata model, canonicalization and fingerprints

- **Status:** Accepted (Phase 3, 2026-12-10)

## Context

Snapshots must cover relational, document and key-value engines without pretending that every
database has tables and columns, and without losing engine-specific metadata (spec §4.2–4.3).

## Decision

- A snapshot is a **flat list of `SchemaObject`s** (`connectors/.../sdk/metadata.py`). Each has an
  engine-native `kind` (`table`, `partitioned_table`, `collection`, `time_series_collection`,
  `key_pattern`, `function_library`, ...), a `path` of names, a `parent_key` (tree for the
  explorer) and an `origin`: `catalog` (read from the engine's catalog) or `inferred` (derived
  from a bounded sample: MongoDB field structure, Redis key patterns).
- Keys are `kind:segment/segment` with percent-encoded segments: stable across captures and
  independent of OIDs or other physical identifiers, so the same object in staging and
  production has the same key.
- Attributes are split into three sections:
  - `definition`: what defines the object; fingerprinted and diffed.
  - `details`: diffed but not fingerprinted (owners, comments, full source text, ACLs).
  - `statistics`: volatile (row estimates, sizes, memory); never compared.
  Long source text is stored in `details` (clipped at 100 000 characters and flagged); its
  SHA-256 is in `definition`, so a body change still changes the fingerprint.
- **Fingerprint** `sha256/dbcl-canonical-v1`: SHA-256 over the sorted (key, per-object SHA-256 of
  canonical JSON of kind, path and definition) of catalog objects, plus the adapter id. Inferred
  objects are excluded (sampling is not deterministic). Discovery options (statistics, source,
  sample sizes) never change it. Canonical JSON: sorted keys, no whitespace, decimals as strings,
  integral floats as integers, bytes as base64, dates as ISO 8601.
- Each adapter documents its **canonicalization rules** (`canonicalization_rules`, stored with
  every snapshot). For example: PostgreSQL column positions are logical (dropped columns are
  skipped) and extension members are represented by the extension; MySQL primary and unique
  keys are indexes, as MySQL implements them; SQLite DDL is fingerprinted after collapsing
  whitespace, and unnamed foreign keys get an identity derived from their columns.
- **Diff** matches objects by key and compares sections recursively (dotted attribute paths,
  depth 6, lists compared whole). Changes carry a `structural` flag (false when only `details`
  changed). There is no rename detection: a rename is reported as removed + added rather than
  guessed.
- Engine-reported text (view definitions, routine bodies) is kept as the engine renders it.
  Fingerprints are therefore comparable within the same engine **major version**; the support
  matrix says so per adapter.

## Consequences

The backend stores and diffs snapshots without knowing any engine. New engines add kinds without
schema changes. Cross-major-version comparisons can show rendering-only differences; Phase 7
(compatibility) will add version-aware normalisation where needed.
