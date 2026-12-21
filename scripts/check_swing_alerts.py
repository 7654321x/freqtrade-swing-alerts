"""Replay 4h alerts locally. --cross-check adds public Binance USD-M history in memory."""

import argparse
from pathlib import Path

import numpy as np
import pandas as pd

from freqtrade.strategy.price_action import BAR, LOOKBACK, WARMUP, price_action_4h


ROOT = Path(__file__).resolve().parents[1] / "user_data/backtest_results"
SAMPLES = {
    "development": [
        "strategy1_v3_5m_20261214/holdout",
        "strategy1_v2_5m_20261214/earlier",
    ],
    "validation": ["strategy1_5m_20261214/data"],
}
HORIZON = 6


def load_bars(symbol: str, folders: list[str]) -> pd.DataFrame:
    source = pd.concat(
        pd.read_feather(ROOT / folder / "futures" / f"{symbol}_USDT_USDT-5m-futures.feather")
        for folder in folders
    ).set_index("date")
    expected = pd.date_range(source.index[0], source.index[-1], freq="5min")
    if not source.index.equals(expected) or not source.index.floor("5min").equals(source.index):
        raise ValueError(f"{symbol}: incomplete or disordered source data")
    groups = source.resample("4h")
    bars = groups.agg({"open": "first", "high": "max", "low": "min", "close": "last"})
    return bars.loc[groups.size().eq(48)].reset_index()


def public_bars(symbol: str, start: str, end: str) -> pd.DataFrame:
    """Read [start, end) in UTC. Reject short pages, gaps, duplicates and out-of-order data."""
    import ccxt

    client = ccxt.binanceusdm({"timeout": 12000})
    dates = pd.date_range(start, end, freq=BAR, tz="UTC", inclusive="left")
    rows = []
    for offset in range(0, len(dates), 900):
        page = dates[offset : offset + 900]
        result = client.fapiPublicGetKlines(
            {
                "symbol": symbol + "USDT",
                "interval": "4h",
                "startTime": int(page[0].timestamp()) * 1000,
                "endTime": int((page[-1] + BAR).timestamp()) * 1000 - 1,
                "limit": 1000,
            }
        )
        rows.extend([int(row[0]), *map(float, row[1:5])] for row in result)
    bars = pd.DataFrame(rows, columns=["date", "open", "high", "low", "close"])
    bars["date"] = pd.to_datetime(bars.date, unit="ms", utc=True)
    if not pd.DatetimeIndex(bars.date).equals(dates):
        raise ValueError(f"{symbol}: incomplete or disordered public history")
    return bars


def summarize(bars: pd.DataFrame, signals: pd.DataFrame) -> dict:
    """Score only complete forward windows. Double touches have no known order."""
    usable = signals.loc[signals.index + HORIZON < len(bars)]
    sign = np.where(usable.side == "top", -1, 1)
    prices = bars.close.to_numpy()
    indices = usable.index.to_numpy()
    outcome = (prices[indices + HORIZON] - prices[indices]) * sign
    upper = prices[indices] + usable.unit.to_numpy()
    lower = prices[indices] - usable.unit.to_numpy()
    first = np.zeros(len(usable), dtype=int)
    intact = np.ones(len(usable), dtype=bool)
    extreme = usable.extreme.to_numpy()
    for step in range(1, HORIZON + 1):
        high = bars.high.to_numpy()[indices + step]
        low = bars.low.to_numpy()[indices + step]
        if step <= 3:
            intact &= np.where(sign == -1, high <= extreme, low >= extreme)
        up = high >= upper
        down = low <= lower
        new = first == 0
        first[new & up & down] = 2
        first[new & up & ~down] = 1
        first[new & down & ~up] = -1
    return {
        "events": len(usable),
        "12h_intact": int(intact.sum()),
        "12h_pct": round(float(100 * intact.mean()), 1) if len(usable) else None,
        "24h_expected": int((outcome > 0).sum()),
        "24h_pct": round(float(100 * (outcome > 0).mean()), 1) if len(usable) else None,
        "intact_and_expected": int((intact & (outcome > 0)).sum()),
        "first_expected": int((first == sign).sum()),
        "first_opposite": int((first == -sign).sum()),
        "both_same_bar": int((first == 2).sum()),
        "neither": int((first == 0).sum()),
    }


def check_stream(bars: pd.DataFrame, alerts: pd.DataFrame) -> None:
    """Advance the 499-bar live window one step at a time, including the open candle."""
    events = []
    for end in range(WARMUP, len(bars)):
        seen = bars.iloc[max(0, end - 497) : end + 2]
        received = price_action_4h(seen, as_of=bars.date.iloc[end] + BAR)
        if end in received.index:
            events.append(received.loc[[end]])
    streamed = pd.concat(events) if events else alerts.iloc[:0]
    pd.testing.assert_frame_equal(alerts, streamed, check_exact=False, rtol=1e-12, atol=1e-12)
    print(
        "ETH streaming matches batch",
        len(bars) - WARMUP,
        "checks",
        len(alerts),
        "alerts",
        int(alerts.deep.sum()),
        "deep",
    )


def compare(bars: pd.DataFrame, *, yearly: bool = False, stream: bool = False) -> None:
    """Use the same signals, timestamps and completed horizons in both modes."""
    original = price_action_4h(bars, as_of=bars.date.iloc[-1] + BAR)
    if stream:
        check_stream(bars, original)
    for mode, alerts in (("classic", original), ("deep", original.loc[original.deep])):
        print(mode, summarize(bars, alerts))
        for side, group in alerts.groupby("side"):
            print(side, summarize(bars, group))
        if mode == "classic":
            for pattern, group in alerts.groupby("pattern"):
                print(pattern, summarize(bars, group))
        if yearly:
            # Group by the breakout study's December to November years, not calendar year.
            years = alerts.date.dt.year + (alerts.date.dt.month == 12).astype(int)
            for year, group in alerts.groupby(years):
                print(f"{year - 1}-12 to {year}-11", summarize(bars, group))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check-stream", action="store_true", help="Replay validation ETH bar by bar"
    )
    parser.add_argument(
        "--cross-check", action="store_true", help="Also fetch public ETH/BTC and SOL/BNB history"
    )
    args = parser.parse_args()
    for sample, folders in SAMPLES.items():
        for symbol in ("ETH", "BTC"):
            bars = load_bars(symbol, folders)
            print(sample, symbol, bars.date.iloc[0], bars.date.iloc[-1] + BAR, len(bars))
            high, low = bars.high, bars.low
            up = high > high.shift().rolling(LOOKBACK).max()
            down = low < low.shift().rolling(LOOKBACK).min()
            baseline = pd.DataFrame(
                {
                    "side": np.where(up, "top", "bottom"),
                    "extreme": np.where(up, high, low),
                    "unit": (high - low).shift().rolling(LOOKBACK).mean(),
                }
            ).loc[(up ^ down) & (bars.index >= WARMUP)]
            print("new extremes", summarize(bars, baseline))
            compare(
                bars,
                yearly=sample == "development",
                stream=args.check_stream and sample == "validation" and symbol == "ETH",
            )
    if args.cross_check:
        for symbols, start, end in (
            (("ETH", "BTC"), "2020-03-01", "2021-12-01"),
            (("SOL", "BNB"), "2021-12-01", "2025-12-01"),
            (("SOL", "BNB"), "2025-12-05", "2026-12-14"),
        ):
            for symbol in symbols:
                print("cross-check", symbol, start, end)
                compare(public_bars(symbol, start, end))


if __name__ == "__main__":
    main()
