# ADR 0013: Granular, three-layer capability model

- **Status:** Accepted (Phase 2, 2026-12-10)

## Decision

Every adapter declares a level (`supported`, `partial`, `unsupported`, `unknown`) with
limitations and conditions for **every** key of a single catalogue
(`connectors/src/dbchangelab_connectors/sdk/capabilities.py`). Three layers exist:

- **declared**: static, in the adapter code;
- **proven**: which declared capabilities passed the conformance suite on which engine
  versions (evidence JSON produced by real-instance runs; shipped as `data/verified.json`);
- **effective**: what one connection can do, computed by `Session.probe_capabilities()` from
  version, privileges, topology and configuration. It can only lower a declared level.

Features from later phases are in the catalogue with their phase number and must be declared
`unsupported`: the registry refuses an adapter that claims an unimplemented feature, so the UI
can never offer something that does not exist. Engine traits (`engine.transactions`,
`engine.transactional_ddl`) are separate from DBChangeLab features.

## Consequences

Adding a feature means adding a catalogue key, implementing it in the SDK and adapters, and
adding conformance tests that prove it before any adapter may declare it.
