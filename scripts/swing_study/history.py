"""Read project candles once per market. Optional public extension uses no user configuration."""

from dataclasses import dataclass

import numpy as np
import pandas as pd

from freqtrade.strategy.chan_structure import SECONDS
from freqtrade.strategy.price_action import validated_bars
from scripts.check_swing_alerts import ROOT, SAMPLES
from scripts.swing_study.inputs import FRAMES as FRAMES


OUTPUT = ROOT / "swing_study"
COINS = ("BTC", "ETH", "SKHYNIX", "MU", "SNDK")
CORE = COINS[:2]
STEP = pd.Timedelta(minutes=5)
START = pd.Timestamp("2026-12-14", tz="UTC")
OHLCV = ("open", "high", "low", "close", "volume")


@dataclass
class Market:
    candles: pd.DataFrame
    funding: pd.Series  # signed credit per unit of a short at each settlement
    funding_rates: pd.Series | None = None  # raw rates, before multiplying by mark price


def read_market(folder, coin, *, complete_days=False, until=None):
    root = ROOT / folder / "futures"
    prefix = f"{coin}_USDT_USDT-"
    bars, rates, marks = (
        pd.read_feather(root / (prefix + name + ".feather"))
        for name in ("5m-futures", "1h-funding_rate", "1h-mark")
    )
    if until is not None:
        # Keep the excluded period out of validation, feature engineering and fitting.
        bars, rates, marks = (
            x.loc[x.date < until].reset_index(drop=True) for x in (bars, rates, marks)
        )
    if complete_days and not bars.empty:
        # The exchange can return part of today even with a UTC stop date.
        start = bars.date.iloc[0].ceil("D")
        end = min(bars.date.iloc[-1] + STEP, pd.Timestamp.now(tz="UTC")).floor("D")
        bars, rates, marks = (
            frame.loc[(frame.date >= start) & (frame.date < end)].reset_index(drop=True)
            for frame in (bars, rates, marks)
        )
    return validate_market(bars, rates, marks, coin)


def validate_market(bars, rates, marks, coin):
    if any(x.empty for x in (bars, rates, marks)):
        raise ValueError(f"{coin}: missing candles, funding or marks")
    validated_bars(bars, last_open=bars.date.max(), interval=STEP)
    if (
        not bars.date.diff().iloc[1:].eq(STEP).all()
        or not np.isfinite(bars.volume).all()
        or (bars.volume < 0).any()
    ):
        raise ValueError(f"{coin}: invalid volume or 5m timeline")
    for x in (marks, rates):
        dates = x.date
        if (
            dates.dt.tz is None
            or not dates.is_monotonic_increasing
            or dates.duplicated().any()
            or not dates.eq(dates.dt.floor("h")).all()
        ):
            raise ValueError(f"{coin}: invalid settlement timeline")
    start, end = bars.date.iloc[0], bars.date.iloc[-1] + STEP
    settles = rates.set_index("date").funding_rate
    # Stock contract frequency varies. Require full coverage at the coarsest observed cadence.
    if (
        settles.index[0] < start
        or settles.index[-1] >= end
        or settles.index[0] - start >= pd.Timedelta("8h")
        or end - settles.index[-1] > pd.Timedelta("8h")
        or (rates.date.diff() > pd.Timedelta("8h")).any()
    ):
        raise ValueError(f"{coin}: incomplete funding")
    if coin in CORE and not settles.index.equals(
        pd.date_range(start, end, freq="8h", inclusive="left")
    ):
        raise ValueError(f"{coin}: missing 8h settlement")
    prices = marks.set_index("date").open.reindex(settles.index)
    if not np.isfinite(settles).all() or not np.isfinite(prices).all() or (prices <= 0).any():
        raise ValueError(f"{coin}: missing funding or settlement mark")
    return Market(bars.reset_index(drop=True), settles * prices, settles)


def resample(bars, tf):
    if tf == "5m":
        return bars
    interval = pd.Timedelta(seconds=SECONDS[tf])
    groups = bars.set_index("date").resample(interval)
    data = groups.agg(dict(zip(OHLCV, ("first", "max", "min", "last", "sum"), strict=True)))
    return data.loc[groups.size().eq(interval // STEP)].reset_index()


def public_extension(coin, end):
    """Fetch complete UTC days starting after the local study, never a forming candle."""
    import ccxt

    if (
        coin not in COINS
        or end <= START
        or end != end.floor("D")
        or end > pd.Timestamp.now(tz="UTC")
    ):
        raise ValueError("Expected a supported market and a completed UTC range")
    client = ccxt.binanceusdm({"timeout": 12000})
    symbol = coin + "USDT"

    def fetch(method, interval=None):
        rows = []
        step = pd.Timedelta(interval).total_seconds() if interval else 3600
        start, stop = int(START.timestamp()) * 1000, int(end.timestamp()) * 1000
        for ts in range(start, stop, int(900 * step * 1000)):
            until = min(ts + int(900 * step * 1000), stop)
            params = {"symbol": symbol, "startTime": ts, "endTime": until - 1, "limit": 1000}
            if interval:
                params["interval"] = interval
            rows.extend(method(params))
        return rows

    def candles(method, tf):
        rows = fetch(method, tf)
        frame = pd.DataFrame(
            [(int(x[0]), *map(float, x[1:6])) for x in rows], columns=["date", *OHLCV]
        )
        frame["date"] = pd.to_datetime(frame.date, unit="ms", utc=True)
        if not pd.DatetimeIndex(frame.date).equals(
            pd.date_range(START, end, freq=pd.Timedelta(tf), inclusive="left")
        ):
            raise ValueError(f"{symbol}: incomplete public {tf} history")
        return frame

    bars = candles(client.fapiPublicGetKlines, "5m")
    marks = candles(client.fapiPublicGetMarkPriceKlines, "1h")
    rows = fetch(client.fapiPublicGetFundingRate)
    if not rows or any(x["symbol"] != symbol for x in rows):
        raise ValueError(f"{symbol}: invalid public funding history")
    times = pd.to_datetime([int(x["fundingTime"]) for x in rows], unit="ms", utc=True)
    if (times - times.floor("h") > pd.Timedelta("1min")).any():
        raise ValueError(f"{symbol}: unexpected funding time")
    rates = pd.DataFrame(
        {"date": times.floor("h"), "funding_rate": [float(x["fundingRate"]) for x in rows]}
    )
    return validate_market(bars, rates, marks, coin)


def samples(coin, end=None):
    """Boundaries are independent. Extension has history for indicators, never for fitting."""
    if coin in CORE:
        for name, folder in zip(("train", "validation"), SAMPLES["development"], strict=True):
            yield name, read_market(folder, coin), None
    recent = read_market(SAMPLES["validation"][0], coin)
    if recent.candles.date.iloc[-1] + STEP != START:
        raise ValueError("Local study end changed. Check the split dates.")
    yield "test", recent, None
    if end is not None:
        extra = public_extension(coin, end)
        combined = pd.concat([recent.candles, extra.candles], ignore_index=True)
        yield (
            "forward",
            Market(
                combined,
                pd.concat([recent.funding, extra.funding]),
                pd.concat([recent.funding_rates, extra.funding_rates]),
            ),
            START,
        )
