"""
Robust z-score anomaly detection (Stage 12.3).

For one metric we compare the CURRENT value with a HISTORY of recent values:

    robust_z = 0.6745 * (current - median(history)) / MAD(history)

    MAD = median absolute deviation = median(|x - median(history)|)

- The median and MAD describe "normal" behaviour. Unlike mean and standard
  deviation, a few old spikes in the history do not distort them.
- 0.6745 scales MAD so the score is comparable to a normal z-score.
- A score above the threshold (default 3.5, a common choice for the
  modified z-score) is flagged as an anomaly.

This module is pure Python (no Prometheus, no network), so it is easy to test.
"""

import math
from dataclasses import dataclass
from statistics import mean, median

# Scaling constant for the modified (robust) z-score.
MAD_SCALE = 0.6745
# Used when the mean absolute deviation is the fallback spread estimate.
MEAN_AD_SCALE = 0.7979
# Score reported when the history has no variation at all but the current
# value differs (e.g. error rate was always 0 and is now 0.2).
MAX_SCORE = 10.0


@dataclass
class AnomalyResult:
    metric: str
    data_available: bool       # False when there are not enough samples
    current: float | None
    baseline_median: float | None
    score: float | None        # robust z-score (positive = above normal)
    is_anomaly: bool
    reason: str                # short human-readable explanation


def _clean(values):
    """Drop None, NaN and infinite values (Prometheus returns NaN when idle)."""
    return [v for v in values if v is not None and math.isfinite(v)]


def robust_z_score(history: list[float], current: float) -> tuple[float, float]:
    """
    Return (score, median). history must contain at least one finite value.

    Spread estimate: MAD; if MAD is 0 (more than half the values identical),
    fall back to the mean absolute deviation; if that is also 0, the history
    is constant and any difference gets MAX_SCORE.
    """
    center = median(history)
    deviations = [abs(x - center) for x in history]
    diff = current - center

    mad = median(deviations)
    if mad > 0:
        return MAD_SCALE * diff / mad, center

    mean_ad = mean(deviations)
    if mean_ad > 0:
        return MEAN_AD_SCALE * diff / mean_ad, center

    if diff == 0:
        return 0.0, center
    return math.copysign(MAX_SCORE, diff), center


def evaluate(
    metric: str,
    history: list[float],
    current: float | None,
    threshold: float = 3.5,
    min_samples: int = 30,
    direction: str = "high",
) -> AnomalyResult:
    """
    Decide whether `current` is anomalous compared with `history`.

    direction:
      "high" - only unusually HIGH values are anomalies (latency, errors, cost)
      "low"  - only unusually LOW values are anomalies
      "both" - both directions
    """
    if direction not in ("high", "low", "both"):
        raise ValueError("direction must be 'high', 'low' or 'both'")

    history = _clean(history)
    if current is None or not math.isfinite(current):
        return AnomalyResult(metric, False, None, None, None, False,
                             "no current value (no traffic or no data)")
    if len(history) < min_samples:
        return AnomalyResult(metric, False, current, None, None, False,
                             f"not enough history ({len(history)} of {min_samples} samples)")

    score, center = robust_z_score(history, current)

    if direction == "high":
        is_anomaly = score > threshold
    elif direction == "low":
        is_anomaly = score < -threshold
    else:
        is_anomaly = abs(score) > threshold

    reason = (
        f"current={current:.4g}, normal (median)={center:.4g}, "
        f"score={score:.2f}, threshold={threshold}"
    )
    return AnomalyResult(metric, True, current, center, score, is_anomaly, reason)
