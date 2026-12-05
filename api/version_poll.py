"""Frequency policy for the optional central version notice."""
import math

INTERVAL = 24 * 3600
RETRY = 3600


def _due_in(last_value, now, interval):
    try:
        last, now = float(last_value), float(now)
    except (TypeError, ValueError, OverflowError):
        return 0.0
    if not math.isfinite(last) or not math.isfinite(now) or last <= 0 or now <= 0:
        return 0.0
    if last > now + 300:
        return 0.0
    return max(0.0, interval - max(0.0, now - last))


def due_in(last_success, now):
    """Minimum time after a successful check; robust to bad/future clocks."""
    return _due_in(last_success, now, INTERVAL)


def retry_in(last_attempt, now):
    """Minimum time after an attempt, even if the process restarted."""
    return _due_in(last_attempt, now, RETRY)
