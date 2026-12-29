"""Hourly bar providers and universe fetch for picker ranking."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Mapping, Protocol, Sequence

from app.picker.failures import evaluate_fetch_failures
from app.picker.windows import (
    DateWindow,
    MonthlyRankingWindow,
    filter_hourly_closes,
    filter_regular_hours_hourly_closes,
)


class SkipSymbol(Exception):
    """Symbol could not be fetched after retries."""

    def __init__(self, symbol: str, reason: str = "fetch_failed") -> None:
        self.symbol = symbol
        self.reason = reason
        super().__init__(f"{symbol}: {reason}")


class HourlyBarProvider(Protocol):
    def get_hourly_closes(
        self,
        symbol: str,
        start: date,
        end: date,
    ) -> Sequence[tuple[datetime | date, float]]:
        """Return ``(timestamp, close)`` bars covering ``[start, end]`` dates."""


@dataclass
class FixtureBarProvider:
    """In-memory provider for unit tests."""

    series: Mapping[str, Sequence[tuple[datetime | date, float]]]
    fail_symbols: set[str] = field(default_factory=set)

    def get_hourly_closes(
        self,
        symbol: str,
        start: date,
        end: date,
    ) -> Sequence[tuple[datetime | date, float]]:
        if symbol in self.fail_symbols:
            raise ConnectionError(f"fixture fail for {symbol}")
        if symbol not in self.series:
            raise KeyError(f"no fixture bars for {symbol}")
        timestamps = [row[0] for row in self.series[symbol]]
        closes = [float(row[1]) for row in self.series[symbol]]
        ts_out, px_out = filter_hourly_closes(timestamps, closes, start, end)
        return list(zip(ts_out, px_out))


class CachingHourlyBarProvider:
    """Share immutable market data between account runs in one process."""

    def __init__(self, provider: HourlyBarProvider):
        self.provider = provider
        self._cache: dict[tuple[str, date, date], tuple[tuple[datetime | date, float], ...]] = {}

    def get_hourly_closes(
        self,
        symbol: str,
        start: date,
        end: date,
    ) -> Sequence[tuple[datetime | date, float]]:
        key = (str(symbol).upper(), start, end)
        if key not in self._cache:
            self._cache[key] = tuple(
                (ts, float(close))
                for ts, close in self.provider.get_hourly_closes(symbol, start, end)
            )
        return self._cache[key]


def fetch_symbol_with_retries(
    provider: HourlyBarProvider,
    symbol: str,
    start: date,
    end: date,
    attempts: int = 3,
) -> list[tuple[datetime | date, float]]:
    """Fetch bars; retry transient errors; raise ``SkipSymbol`` when exhausted."""
    if attempts < 1:
        raise ValueError("attempts must be >= 1")
    last_exc: Exception | None = None
    for _ in range(attempts):
        try:
            rows = list(provider.get_hourly_closes(symbol, start, end))
            return rows
        except SkipSymbol:
            raise
        except Exception as exc:  # noqa: BLE001 — retry then skip
            last_exc = exc
    reason = type(last_exc).__name__ if last_exc else "fetch_failed"
    raise SkipSymbol(symbol, reason=reason)


@dataclass(frozen=True)
class SymbolWindowCloses:
    opt_closes: list[float]
    score_closes: list[float]
    opt_seed_closes: list[float] = field(default_factory=list)
    score_seed_closes: list[float] = field(default_factory=list)


@dataclass(frozen=True)
class UniverseBarsResult:
    ok: dict[str, SymbolWindowCloses]
    skipped: list[tuple[str, str]]
    abort: bool
    failure_pct: float


@dataclass(frozen=True)
class MonthlyWindowCloses:
    month: str
    opt_closes: list[float]
    score_closes: list[float]
    opt_seed_closes: list[float]
    score_seed_closes: list[float]


@dataclass(frozen=True)
class UniverseMonthlyBarsResult:
    ok: dict[str, list[MonthlyWindowCloses]]
    skipped: list[tuple[str, str]]
    abort: bool
    failure_pct: float


def fetch_universe_bars(
    symbols: Sequence[str],
    provider: HourlyBarProvider,
    opt_window: DateWindow,
    score_window: DateWindow,
    attempts: int = 3,
    fail_threshold: float = 0.30,
) -> UniverseBarsResult:
    """Fetch opt+score closes per symbol; abort when skip rate > threshold."""
    ok: dict[str, SymbolWindowCloses] = {}
    skipped: list[tuple[str, str]] = []
    # Fetch once over the full span covering both windows.
    span_start = min(opt_window.start, score_window.start) - timedelta(days=14)
    span_end = max(opt_window.end, score_window.end)

    total = len(symbols)
    for i, symbol in enumerate(symbols, start=1):
        if i == 1 or i % 25 == 0 or i == total:
            print(f"picker_fetch {i}/{total} symbol={symbol}", flush=True)
        try:
            rows = fetch_symbol_with_retries(
                provider, symbol, span_start, span_end, attempts=attempts
            )
            timestamps = [r[0] for r in rows]
            closes = [float(r[1]) for r in rows]
            ordered = sorted(
                zip(timestamps, closes, strict=True),
                key=lambda item: (
                    item[0].isoformat() if hasattr(item[0], "isoformat") else str(item[0]),
                ),
            )
            timestamps = [row[0] for row in ordered]
            closes = [row[1] for row in ordered]
            timestamps, closes = filter_regular_hours_hourly_closes(timestamps, closes)
            _, opt_closes = filter_hourly_closes(
                timestamps, closes, opt_window.start, opt_window.end
            )
            _, score_closes = filter_hourly_closes(
                timestamps, closes, score_window.start, score_window.end
            )
            _, opt_seed = filter_hourly_closes(
                timestamps, closes, span_start, opt_window.start - timedelta(days=1)
            )
            _, score_seed = filter_hourly_closes(
                timestamps, closes, span_start, score_window.start - timedelta(days=1)
            )
            if len(opt_closes) < 2 or len(score_closes) < 2:
                skipped.append((symbol, "insufficient_bars"))
                continue
            if len(opt_seed) < 20 or len(score_seed) < 20:
                skipped.append((symbol, "insufficient_seed_bars"))
                continue
            ok[symbol] = SymbolWindowCloses(
                opt_closes=opt_closes,
                score_closes=score_closes,
                opt_seed_closes=opt_seed[-20:],
                score_seed_closes=score_seed[-20:],
            )
        except SkipSymbol as exc:
            skipped.append((symbol, exc.reason))

    evaluation = evaluate_fetch_failures(
        total_symbols=len(symbols),
        failed_or_skipped=len(skipped),
        threshold=fail_threshold,
    )
    return UniverseBarsResult(
        ok=ok,
        skipped=skipped,
        abort=evaluation.abort,
        failure_pct=evaluation.failure_pct,
    )


def fetch_universe_monthly_bars(
    symbols: Sequence[str],
    provider: HourlyBarProvider,
    windows: Sequence[MonthlyRankingWindow],
    attempts: int = 3,
    fail_threshold: float = 0.30,
) -> UniverseMonthlyBarsResult:
    """Fetch six score months and their separate optimize/seed periods."""
    if not windows:
        raise ValueError("at least one monthly ranking window is required")
    first_opt = min(window.optimize.start for window in windows)
    span_start = first_opt - timedelta(days=14)
    span_end = max(window.score.end for window in windows)
    ok: dict[str, list[MonthlyWindowCloses]] = {}
    skipped: list[tuple[str, str]] = []
    total = len(symbols)
    for i, symbol in enumerate(symbols, start=1):
        if i == 1 or i % 25 == 0 or i == total:
            print(f"picker_fetch {i}/{total} symbol={symbol}", flush=True)
        try:
            rows = fetch_symbol_with_retries(
                provider, symbol, span_start, span_end, attempts=attempts
            )
            rows.sort(key=lambda row: row[0].isoformat() if hasattr(row[0], "isoformat") else str(row[0]))
            timestamps = [row[0] for row in rows]
            closes = [float(row[1]) for row in rows]
            timestamps, closes = filter_regular_hours_hourly_closes(timestamps, closes)
            monthly: list[MonthlyWindowCloses] = []
            error = ""
            for window in windows:
                _, opt = filter_hourly_closes(
                    timestamps, closes, window.optimize.start, window.optimize.end
                )
                _, score = filter_hourly_closes(
                    timestamps, closes, window.score.start, window.score.end
                )
                _, opt_seed = filter_hourly_closes(
                    timestamps, closes, span_start, window.optimize.start - timedelta(days=1)
                )
                _, score_seed = filter_hourly_closes(
                    timestamps, closes, span_start, window.score.start - timedelta(days=1)
                )
                if len(opt) < 2:
                    error = f"month_{window.month}:insufficient_opt_bars"
                    break
                if len(score) < 2:
                    error = f"month_{window.month}:insufficient_score_bars"
                    break
                if len(opt_seed) < 20 or len(score_seed) < 20:
                    error = f"month_{window.month}:insufficient_seed_bars"
                    break
                monthly.append(
                    MonthlyWindowCloses(
                        month=window.month,
                        opt_closes=opt,
                        score_closes=score,
                        opt_seed_closes=opt_seed[-20:],
                        score_seed_closes=score_seed[-20:],
                    )
                )
            if error:
                skipped.append((symbol, error))
                continue
            ok[symbol] = monthly
        except SkipSymbol as exc:
            skipped.append((symbol, exc.reason))

    evaluation = evaluate_fetch_failures(
        total_symbols=len(symbols),
        failed_or_skipped=len(skipped),
        threshold=fail_threshold,
    )
    return UniverseMonthlyBarsResult(
        ok=ok,
        skipped=skipped,
        abort=evaluation.abort,
        failure_pct=evaluation.failure_pct,
    )
