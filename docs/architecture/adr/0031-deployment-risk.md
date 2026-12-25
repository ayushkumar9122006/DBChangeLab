# ADR 0031: Deployment risk assessment

- **Status:** Accepted (Phase 12, 2026-12-25)

## Context

The architecture report planned per-engine cost models and experiment extrapolation, with
ranges, assumptions and confidence. There is no data to calibrate a cost model.

## Decision

- A rule-based verdict over stored evidence, with every reason listed. No score, no model.
- Durations are measured, or size over wide stated throughput ranges, or unknown.
- Experiments count only for identical statements. They are not scaled to other data sizes.
- Missing required evidence gives "inconclusive", never "pass".
- Assessments are stored for Phase 13 to compare with outcomes.

## Consequences

Ranges are wide. Calibration needs recorded outcomes, which Phase 13 starts to collect.
