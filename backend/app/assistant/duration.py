"""A transparent baseline for migration duration, evaluated on the project's own outcomes.

The model is one number: the median ratio of actual to predicted duration. It is offered
only when leaving each sample out in turn shows that it would have done better than the
uncorrected estimate. No data is shared between organizations.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from statistics import median
from typing import Literal

METHOD = "median-ratio-v1"
MIN_SAMPLES = 5


@dataclass(frozen=True)
class Sample:
    verification_id: str
    predicted_low: float
    predicted_high: float
    actual: float
    deployed_at: str


@dataclass(frozen=True)
class Evaluation:
    method: str
    status: Literal["insufficient_data", "no_improvement", "usable"]
    samples: int
    within_range: int
    # Typical multiplicative error: 2.0 means off by a factor of two.
    error_factor: float | None
    corrected_error_factor: float | None
    correction: float | None


def _ratio(sample: Sample) -> float:
    # Geometric middle of the range; a millisecond floor avoids dividing by zero.
    middle = math.sqrt(max(sample.predicted_low, 1e-3) * max(sample.predicted_high, 1e-3))
    return max(sample.actual, 1e-3) / middle


def evaluate(samples: list[Sample]) -> Evaluation:
    within = sum(s.predicted_low <= s.actual <= s.predicted_high for s in samples)
    if len(samples) < MIN_SAMPLES:
        return Evaluation(METHOD, "insufficient_data", len(samples), within, None, None, None)
    ratios = [_ratio(s) for s in samples]
    plain = median(abs(math.log(r)) for r in ratios)
    left_out = median(
        abs(math.log(r / median(ratios[:i] + ratios[i + 1 :]))) for i, r in enumerate(ratios)
    )
    better = left_out < plain
    return Evaluation(
        METHOD,
        "usable" if better else "no_improvement",
        len(samples),
        within,
        round(math.exp(plain), 3),
        round(math.exp(left_out), 3),
        round(median(ratios), 3) if better else None,
    )
