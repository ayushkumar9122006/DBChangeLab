# ADR 0034: Evidence-grounded assistant and duration baseline

- **Status:** Accepted (Phase 15, 2026-12-25). Extends [ADR 0010](0010-ai-provider.md).

## Decision

- Retrieval is the passport's evidence for one change, not a vector index: it is small and exact.
- Prepared questions are answered by rules, so the feature works with no provider.
- The model receives evidence in the prompt and has no tools. ADR 0010 foresaw tool calls;
  a fixed evidence list is simpler to audit and limits what injected text can do.
- Provider key per server, opt-in per organization, off by default.
- The only learned value is a median duration ratio, offered only if leave-one-out improves.

## Consequences

Questions about several changes are not supported. Citation checking is by existence only.
