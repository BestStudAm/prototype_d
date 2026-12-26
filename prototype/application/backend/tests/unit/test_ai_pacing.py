from datetime import UTC, datetime, timedelta

from app.ai.service import pacing_delay


def test_five_calls_per_minute_are_evenly_spaced() -> None:
    start = datetime(2026, 12, 26, tzinfo=UTC)
    calls = [start]
    for _ in range(5):
        delay = pacing_delay(calls[-1], calls[-1], 5, None)
        assert 12 <= delay <= 13
        calls.append(calls[-1] + timedelta(seconds=delay))
    assert (calls[-1] - start).total_seconds() > 60
    assert pacing_delay(calls[-1], start, 5, None) == 0


def test_cooldown_dominates_spacing() -> None:
    start = datetime(2026, 12, 26, tzinfo=UTC)
    assert pacing_delay(start, start, 5, start + timedelta(seconds=60)) == 60
