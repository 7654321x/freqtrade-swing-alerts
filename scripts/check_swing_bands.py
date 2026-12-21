"""Audit chart signals against the local 5m tape. No account or network required."""

import argparse
import json
import subprocess
from pathlib import Path

import pandas as pd

from freqtrade.strategy.chan_structure import SECONDS, chan_chart
from scripts.check_swing_alerts import ROOT, SAMPLES
from scripts.swing_study.history import COINS, CORE, FRAMES, STEP, resample


WORKER = Path(__file__).with_suffix(".mjs")
OUTPUT = ROOT / "swing_bands"


def coverage(bars, events):
    """Retrospective 4h benchmark. None of these labels are sent to the chart."""
    result = []
    times = pd.Series(pd.DatetimeIndex(bars.date).as_unit("s").asi8)
    for side, price in (("top", bars.high), ("bottom", -bars.low)):
        # First occurrence wins a tie. Use the same 27-bar warm-up and six
        # following bars for every method, regardless of its confirmation time.
        peak = (price > price.rolling(6).max().shift(1)) & (
            price >= price.rolling(6).max().shift(-6)
        )
        peak.iloc[:27] = False
        actual = times[peak]
        same = events[
            (events.side == side) & events["pivot"].between(times.iloc[27], times.iloc[-7])
        ]
        for kind, group in same.groupby("kind", sort=False):
            matched = group["pivot"].isin(actual)
            first = group.first_direction_24h.dropna() if "first_direction_24h" in group else []
            result.append(
                {
                    "side": side,
                    "kind": kind,
                    "signals": len(group),
                    "pivots": len(actual),
                    "matched": int(matched.sum()),
                    "missed": len(actual) - group.loc[matched, "pivot"].nunique(),
                    "first_24h_n": len(first) if len(first) else None,
                    "first_24h_correct": int(first.sum()) if len(first) else None,
                }
            )
    return pd.DataFrame(result)


def replay(source, tf):
    bars = resample(source, tf)
    interval = pd.Timedelta(seconds=SECONDS[tf])
    chart = chan_chart(bars, tf, as_of=bars.date.iloc[-1] + interval, breaches=False)
    chart.pop("macd")
    chart["structure"] = [s for s in chart["structure"] if s["stage"] == "local"]
    chart["oscillators"] = [row[:2] for row in chart["oscillators"]]
    values = bars[["open", "high", "low", "close", "volume"]].copy()
    values.insert(0, "time", pd.DatetimeIndex(bars.date).as_unit("s").asi8)
    detail = None
    if tf == "4h":
        detail = {
            "start": int(source.date.iloc[0].timestamp()),
            "rows": source[["high", "low", "close", "volume"]].to_numpy().tolist(),
        }
    data = {
        "rows": list(values.itertuples(index=False, name=None)),
        "chart": chart,
        "seconds": SECONDS[tf],
        "detail": detail,
    }
    process = subprocess.run(
        ["node", str(WORKER)],
        input=json.dumps(data, allow_nan=False, separators=(",", ":")),
        text=True,
        encoding="utf-8",
        stdout=subprocess.PIPE,
        check=True,
    )
    result = json.loads(process.stdout)
    events = pd.DataFrame(result["output"])
    return events, result["verified"], coverage(bars, events) if tf == "4h" else None


def history():
    frames, benchmarks, checks = [], [], 0
    for fold, folder in zip(
        ("early", "middle", "recent"), SAMPLES["development"] + SAMPLES["validation"], strict=True
    ):
        for coin in COINS if fold == "recent" else CORE:
            path = ROOT / folder / "futures" / f"{coin}_USDT_USDT-5m-futures.feather"
            source = pd.read_feather(path)
            if not source.date.diff().iloc[1:].eq(STEP).all():
                raise ValueError(f"Non-contiguous 5m data in {path}")
            for tf in FRAMES if fold == "recent" and coin == "ETH" else ("4h",):
                data, count, benchmark = replay(source, tf)
                checks += count
                frames.append(data.assign(coin=coin, fold=fold, timeframe=tf))
                if benchmark is not None:
                    benchmarks.append(benchmark.assign(coin=coin, fold=fold))
                print(f"{fold} {coin} {tf}: {count} prefix checks", flush=True)
    return pd.concat(frames, ignore_index=True), checks, pd.concat(benchmarks, ignore_index=True)


def summarize(events):
    rows = []
    keys = ["fold", "coin", "timeframe", "kind"]
    for values, data in events.groupby(keys, sort=False):
        eligible = data.dropna(subset=["direction"])
        paired = eligible.dropna(subset=["original_at", "turn_at"])
        lead = (paired.original_at - paired.turn_at) / 3600
        timed = eligible.dropna(subset=["first"])
        warning_lead = (timed.turn_at - timed["first"]) / 60
        first_moves = timed.first_direction_24h.dropna()
        rows.append(
            {
                **dict(zip(keys, values, strict=True)),
                "n": len(eligible),
                "intact": int(eligible.intact.sum()),
                "direction": int(eligible.direction.sum()),
                "mean_delay": eligible.delay.mean(),
                "same_pivot": len(paired),
                "mean_earlier_hours": lead.mean(),
                "confirmed": eligible.turn_at.notna().sum() if values[-1] == "risk" else None,
                "median_minutes_to_confirmation": warning_lead.median()
                if warning_lead.notna().any()
                else None,
                "before_extreme": (timed["first"] < timed.extreme_at).sum() if len(timed) else None,
                "first_24h_n": len(first_moves) if len(timed) else None,
                "first_24h_correct": int(first_moves.sum()) if len(first_moves) else None,
            }
        )
    return pd.DataFrame(rows)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--save", action="store_true", help="Save the audit and per-signal records")
    args = parser.parse_args()
    events, checks, benchmark = history()
    table = summarize(events)
    print(table.round(3).to_string(index=False))
    print(benchmark.to_string(index=False))
    print(checks, "truncated replays matched the chart")
    if args.save:
        OUTPUT.mkdir(parents=True, exist_ok=True)
        table.to_csv(OUTPUT / "summary.csv", index=False)
        benchmark.to_csv(OUTPUT / "coverage.csv", index=False)
        for name in ("pivot", "closed_at", "original_at", "turn_at", "first", "extreme_at"):
            events[name] = pd.to_datetime(events[name], unit="s", utc=True)
        events.to_csv(OUTPUT / "events.csv", index=False)
