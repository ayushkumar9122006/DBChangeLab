# ADR 0033: Change passport

- **Status:** Accepted (Phase 14, 2026-12-25)

## Context

The evidence about a change is spread over many tables, some of which change or are deleted.

## Decision

- Store a sealed copy with its SHA-256; no UPDATE grant.
- Use the evidence the latest risk assessment names, not whatever is newest.
- State every missing section.
- Redact the connection's secrets before hashing; leave out sampled rows.
- Render Markdown and HTML from the stored document without a templating library.
- No server-side PDF: printing the HTML needs no new dependency or font handling.

## Consequences

Copies use storage. Without signing, a file proves nothing by itself.
