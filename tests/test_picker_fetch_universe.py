from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from app.picker.bars import FixtureBarProvider, fetch_universe_bars
from app.picker.windows import DateWindow

ET = ZoneInfo("America/New_York")


def _series(start: date, days: int, base: float = 100.0) -> list[tuple[datetime, float]]:
    rows: list[tuple[datetime, float]] = []
    px = base
    for i in range(days):
        d = start + timedelta(days=i)
        if d.weekday() >= 5:
            continue
        for hour in range(10, 17):
            rows.append((datetime(d.year, d.month, d.day, hour, 30, tzinfo=ET), px))
        px *= 1.001
    return rows


def test_fetch_universe_abort_when_over_30_percent_skip() -> None:
    opt = DateWindow(start=date(2026, 9, 4), end=date(2026, 9, 10))
    score = DateWindow(start=date(2026, 9, 11), end=date(2026, 10, 11))
    span_start = date(2026, 8, 20)
    symbols = [f"S{i}" for i in range(10)]
    series = {s: _series(span_start, 60, base=100 + i) for i, s in enumerate(symbols)}
    fail = {"S0", "S1", "S2", "S3"}  # 40%
    provider = FixtureBarProvider(series=series, fail_symbols=fail)
    result = fetch_universe_bars(symbols, provider, opt, score, attempts=1)
    assert result.abort is True
    assert len(result.skipped) == 4


def test_fetch_universe_proceeds_under_threshold() -> None:
    opt = DateWindow(start=date(2026, 9, 4), end=date(2026, 9, 10))
    score = DateWindow(start=date(2026, 9, 11), end=date(2026, 10, 11))
    span_start = date(2026, 8, 20)
    symbols = [f"S{i}" for i in range(10)]
    series = {s: _series(span_start, 60, base=100 + i) for i, s in enumerate(symbols)}
    fail = {"S0", "S1"}  # 20%
    provider = FixtureBarProvider(series=series, fail_symbols=fail)
    result = fetch_universe_bars(symbols, provider, opt, score, attempts=1)
    assert result.abort is False
    assert set(result.ok) == set(symbols) - fail
    assert len(result.ok["S5"].opt_closes) >= 2
    assert len(result.ok["S5"].score_closes) >= 2
    assert len(result.ok["S5"].opt_seed_closes) == 20
    assert len(result.ok["S5"].score_seed_closes) == 20


def test_fetch_universe_requires_twenty_prior_rth_hourly_bars() -> None:
    opt = DateWindow(start=date(2026, 9, 4), end=date(2026, 9, 10))
    score = DateWindow(start=date(2026, 9, 11), end=date(2026, 10, 11))
    rows: list[tuple[datetime, float]] = []
    for day in range(1, 3):
        for hour in range(10, 17):
            rows.append((datetime(2026, 9, day, hour, 30, tzinfo=ET), 100.0))
    # 14 regular bars precede the optimization window: the engine must skip.
    for day in range(4, 12):
        d = date(2026, 9, day)
        for hour in range(10, 17):
            rows.append((datetime(d.year, d.month, d.day, hour, 30, tzinfo=ET), 101.0))
    provider = FixtureBarProvider(series={"AAA": rows})
    result = fetch_universe_bars(["AAA"], provider, opt, score, attempts=1)
    assert result.ok == {}
    assert result.skipped == [("AAA", "insufficient_seed_bars")]
