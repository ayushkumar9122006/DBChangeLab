# ADR 0024: Graph certainty and confidence

- **Status:** Accepted (Phase 5, 2026-12-11)

## Context

The graph must not present speculative relationships as facts. Two independent things can
make an edge doubtful: the evidence (static analysis may be exact, inferred or uncertain), and
the match between a name in code and an object in a snapshot.

## Decision

- Three certainties, shown everywhere: **confirmed**, **inferred**, **uncertain**.
- An edge's certainty is the **weaker** of the evidence certainty and a cap set by how the
  name matched (exact → confirmed, normalized → inferred, ambiguous / overlapping pattern /
  not found → uncertain). Calls between functions are never above inferred; sampled structure
  (Redis key patterns, MongoDB fields) is never above inferred.
- An ambiguous name is linked to **no** candidate; the candidates are listed in the evidence.
  A name with no match becomes a `not_found` node rather than being dropped.
- A traversal path's certainty is the weakest hop. A hop can count for less than its edge,
  for example code that reads a whole table without naming columns counts as uncertain when
  the blast radius starts from one column.
- **Confidence** is a fixed product of evidence and match factors. It ranks edges and is
  explicitly **not a probability**; it is not calibrated against outcomes. No machine learning
  is used.

## Consequences

Simple, explainable rules that are easy to test (`tests/test_graph_unit.py`). Some real
dependencies will show as inferred or uncertain because the code does not say enough;
improving the analyser, not loosening the rules, is how they become confirmed.
