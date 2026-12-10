# ADR 0020: Source analysis as a separate pure library (tree-sitter + sqlglot)

- **Status:** Accepted (Phase 4, 2026-12-10)

## Decision

- Source analysis lives in its own workspace package, `analysis/` (`dbchangelab-analysis`).
  It takes a directory and returns findings. It has no database, network, GitHub or
  backend dependency. An import-linter contract forbids `app.source` and the analyser from
  importing database connectors, so source analysis can never open a database connection.
- Parsing uses tree-sitter (Python, JavaScript, TypeScript, TSX) because it is
  error-tolerant: a file with syntax errors is still analysed, and the error count is
  recorded (`parse_errors`). SQL is parsed with sqlglot, with a regex fallback for
  statements sqlglot cannot represent.
- Detectors are per framework or library and emit facts with an explicit certainty
  (`exact`, `inferred`, `uncertain`). A second pass resolves clients and models imported
  from other files, one import deep.
- A golden test scans `demo/` and compares the full result with a checked-in snapshot,
  so any change in what is detected shows up in review.
- The analyser runs inside the Celery worker, in the same process. It does not need its own
  service.

## Alternatives considered

- Python `ast` plus a JS parser in Node: two toolchains, and neither tolerates syntax errors.
- Semgrep / CodeQL: heavy runtime dependencies, licensing constraints for some uses, and
  findings that would still need mapping to database objects.
- Regex-only scanning: cannot attach findings to functions, decorators or classes, and would
  overstate coverage (Part 0 forbids that).
- A separate analysis microservice: no isolation or scaling need yet (rule: no unnecessary
  microservices).
