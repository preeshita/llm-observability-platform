"""Tests for the robust z-score anomaly detector (Stage 12.3.1)."""

import math

import pytest

from anomaly_detector.detector import MAX_SCORE, evaluate, robust_z_score

# A "normal" latency history: about 25 s with small variation.
NORMAL_LATENCY = [24.0, 25.0, 26.0, 25.5, 24.5, 25.0, 26.5, 23.5, 25.0, 24.8] * 3  # 30 samples


def test_normal_value_is_not_an_anomaly():
    result = evaluate("p95_latency_seconds", NORMAL_LATENCY, 25.7)
    assert result.data_available is True
    assert result.is_anomaly is False
    assert abs(result.score) < 3.5


def test_spike_is_an_anomaly():
    result = evaluate("p95_latency_seconds", NORMAL_LATENCY, 55.0)
    assert result.is_anomaly is True
    assert result.score > 3.5
    assert result.baseline_median == pytest.approx(25.0)


def test_old_spikes_do_not_hide_a_new_spike():
    # Two big outliers in the history would inflate a normal standard deviation;
    # the median/MAD baseline stays robust.
    history = NORMAL_LATENCY[:-2] + [110.0, 115.0]
    result = evaluate("p95_latency_seconds", history, 55.0)
    assert result.is_anomaly is True


def test_direction_high_ignores_drops():
    result = evaluate("p95_latency_seconds", NORMAL_LATENCY, 5.0, direction="high")
    assert result.score < -3.5
    assert result.is_anomaly is False


def test_direction_both_flags_drops():
    result = evaluate("request_rate", NORMAL_LATENCY, 5.0, direction="both")
    assert result.is_anomaly is True


def test_not_enough_history():
    result = evaluate("p95_latency_seconds", NORMAL_LATENCY[:5], 55.0, min_samples=30)
    assert result.data_available is False
    assert result.is_anomaly is False
    assert "not enough history" in result.reason


def test_no_current_value_when_idle():
    # Prometheus returns NaN for ratios when there is no traffic.
    result = evaluate("error_ratio", NORMAL_LATENCY, float("nan"))
    assert result.data_available is False
    assert result.is_anomaly is False


def test_nan_values_in_history_are_ignored():
    history = NORMAL_LATENCY + [float("nan")] * 10
    result = evaluate("p95_latency_seconds", history, 25.2)
    assert result.data_available is True
    assert result.is_anomaly is False


def test_constant_zero_history_then_errors_is_an_anomaly():
    # Error ratio was always 0, now 20 % of requests fail.
    result = evaluate("error_ratio", [0.0] * 40, 0.2)
    assert result.score == MAX_SCORE
    assert result.is_anomaly is True


def test_constant_history_same_value_is_normal():
    result = evaluate("error_ratio", [0.0] * 40, 0.0)
    assert result.score == 0.0
    assert result.is_anomaly is False


def test_mostly_identical_history_uses_fallback_spread():
    # More than half the values are 0 -> MAD is 0 -> mean absolute deviation is used.
    history = [0.0] * 25 + [0.1, 0.2, 0.1, 0.15, 0.05]
    score, center = robust_z_score(history, 0.05)
    assert center == 0.0
    assert math.isfinite(score)


def test_invalid_direction_raises():
    with pytest.raises(ValueError):
        evaluate("x", NORMAL_LATENCY, 1.0, direction="sideways")
