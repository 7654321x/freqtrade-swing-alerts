"""Read-only price action and structure markers for Show Chart Areas."""

import logging
from datetime import datetime

import pandas as pd

from freqtrade.constants import Config
from freqtrade.enums import CandleType
from freqtrade.ft_types import AnnotationType


logger = logging.getLogger(__name__)


def is_swing_market(config: Config, pair: str, timeframe: str) -> bool:
    return timeframe == "4h" and _binance_future(config, pair)


def _binance_future(config: Config, pair: str) -> bool:
    return (
        pair.endswith("/USDT:USDT")
        and config.get("candle_type_def") == CandleType.FUTURES
        and config.get("exchange", {}).get("name", "").lower() in {"binance", "binanceusdm"}
    )


def _structure_points(pair, timeframe, bars, now, occupied):
    from freqtrade.rpc.chan_market import structure_snapshot

    symbol = pair.split("/")[0] + "USDT"
    result = structure_snapshot(symbol, timeframe, bars, now, breaches=False)
    times = {int(b.date.timestamp()): b for b in bars.itertuples(index=False)}
    points = []
    for s in result["structure"]:
        top = s["side"] == "top"
        bar = times[s["time"]]
        grade = s["grade"]
        point = "顶" if top else "底"
        label, shape, color = {
            "watch": (point, "circle", "#e4a534"),
            "turn": (point, "circle", "#c56618"),
            "strong": (point + " ★", "triangle", "#ca2148" if top else "#007c66"),
            "local": (point, "triangle", "#e34763" if top else "#06ac89"),
            "trend": ("下跌中" if top else "上涨中", "roundRect", "#3575d4"),
        }[grade]
        key = (s["time"], s["side"])
        offset = s["unit"] * (0.55 if key in occupied else 0.16)
        if key in occupied and grade in {"watch", "turn", "local"}:
            label = ""
        occupied.add(key)
        points.append(
            {
                "type": "point",
                "x": bar.date.to_pydatetime(),
                "y": float(bar.high + offset if top else bar.low - offset),
                "label": label,
                "shape": shape,
                "rotate": 180 if top else 0,
                "size": 7 if grade == "watch" else 10,
                "color": color,
            }
        )
    return points


def swing_annotations(
    config: Config,
    pair: str,
    timeframe: str,
    bars: pd.DataFrame,
    *,
    as_of: datetime,
    interactive: bool = False,
) -> list[AnnotationType]:
    """Only the interactive paper chart may supplement its own candles with public sub-bars."""
    from freqtrade.strategy.chan_structure import LOWER, SECONDS

    show_structure = (
        interactive
        and config.get("dry_run") is True
        and config.get("strategy") in ("Swing4hPaper", "Swing4hTopShortPaper")
        and _binance_future(config, pair)
        and timeframe in LOWER
    )
    if not show_structure and not is_swing_market(config, pair, timeframe):
        return []

    # Strategy initialization also imports RPCManager via DataProvider.
    from freqtrade.strategy.price_action import WARMUP, price_action_snapshot
    from freqtrade.strategy.swing_entries import top_short_events

    if len(bars) <= WARMUP:
        return []
    if not bars.index.is_unique:
        bars = bars.reset_index(drop=True)
    points: list[AnnotationType] = []
    occupied = set()
    try:
        interval = pd.Timedelta(seconds=SECONDS[timeframe])
        now = pd.Timestamp(as_of)
        closed = bars.loc[bars.date + interval <= now]
        signals, _ = price_action_snapshot(closed, as_of=now, interval=interval)
        if timeframe == "4h":
            for signal in signals.loc[signals.deep].itertuples():
                occupied.add((int(signal.date.timestamp()), signal.side))
                points.append(_deep_point(bars, signal))
        if show_structure:
            if "volume" in closed:
                highs = closed.set_index("date").high
                for event in top_short_events(closed, signals, as_of=now, interval=interval):
                    date = pd.Timestamp(event["time"], unit="s", tz="UTC")
                    occupied.add((event["time"], "top"))
                    points.append(
                        {
                            "type": "point",
                            "x": date.to_pydatetime(),
                            "y": float(highs.at[date]),
                            "label": "顶空",
                            "shape": "triangle",
                            "rotate": 180,
                            "size": 12,
                            "color": "#7935b4",
                        }
                    )
            points.extend(_structure_points(pair, timeframe, bars, now, occupied))
    except (ValueError, TypeError, AttributeError, KeyError) as error:
        # Invalid chart data should not obscure existing strategy annotations.
        logger.warning("Skipping invalid %s markers for %s: %s", timeframe, pair, error)
    return points


def _deep_point(bars, signal) -> AnnotationType:
    top = signal.side == "top"
    return {
        "type": "point",
        "x": signal.date.to_pydatetime(),
        "y": float(bars.at[signal.Index, "high" if top else "low"]),
        "label": "顶" if top else "底",
        "shape": "triangle",
        "rotate": 180 if top else 0,
        "size": 11,
        "color": "#df4561" if top else "#009879",
    }
