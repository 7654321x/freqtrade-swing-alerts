"""Display a fixed, local comparison without letting future outcomes enter a signal."""

import json
import logging
from pathlib import Path

import numpy as np

from freqtrade.strategy.chan_structure import LOWER, SECONDS
from freqtrade.strategy.swing_factors import FEATURES, probabilities, short_factors


logger = logging.getLogger(__name__)
PANEL = Path(__file__).resolve().parents[2] / "user_data/backtest_results/swing_study/panel.json"


def _periods(report, symbol):
    """Select only the displayed fields and reject partial or incompatible snapshots."""
    periods = {}
    for tf in LOWER:
        item = report["frames"][tf]["markets"][symbol]
        eligible, down = int(item["eligible"]), int(item["down"])
        if not 0 <= down <= eligible:
            raise ValueError("Invalid research count")
        regimes = {}
        for reg in ("up", "down", "range", "unknown"):
            group = item["regimes"].get(reg, {"n": 0, "down": 0})
            n, hits = int(group["n"]), int(group["down"])
            if not 0 <= hits <= n:
                raise ValueError("Invalid regime count")
            regimes[reg] = {"n": n, "down": hits}
        if sum(x["n"] for x in regimes.values()) != eligible:
            raise ValueError("Incomplete regime coverage")
        returns = {}
        for key in ("base", "trend"):
            raw = item["returns"][key]
            row = {k: float(raw[k]) for k in ("net", "drawdown", "net_double_slip")}
            row["n"] = int(raw["n"])
            row["payoff"] = float(raw["payoff"]) if raw["payoff"] is not None else None
            row["win_pct"] = float(raw["win_pct"]) if row["n"] else None
            if not 0 <= row["n"] <= eligible:
                raise ValueError("Invalid trade count")
            returns[key] = row
        periods[tf] = {"eligible": eligible, "down": down, "regimes": regimes, "returns": returns}
    return periods


def research_snapshot(symbol, timeframe, bars, events, now):
    """Read only local aggregate data. No fit, account access or market requests on refresh."""
    features = short_factors(bars, events, SECONDS[timeframe])
    context = {}
    for time, row in features.iterrows():
        context[str(time)] = {
            "regime": row.regime,
            "peak_rsi": round(row.peak_rsi, 1),
            "k_drop": round(row.k_drop, 1),
            "macd_weakening": bool(row.macd_change < 0),
            "atr_pct": round(row.atr_pct, 2),
            "volume_ratio": round(row.volume_ratio, 2),
        }
    response = {"state": "unavailable", "context": context}
    try:
        report = json.loads(PANEL.read_text(encoding="utf-8"))
        if report["version"] != 1 or report["features"] != list(FEATURES):
            raise ValueError("Unexpected feature schema")
        if symbol not in report["starts"]:
            return {**response, "state": "uncovered"}
        if now < report["cutoff"]:
            return {**response, "state": "before_test"}
        section = report["frames"][timeframe]
        supported = symbol in {"BTCUSDT", "ETHUSDT"}
        state = section["status"] if supported else "transfer"
        if supported and state == "passed" and section["model"]:
            # Even a validated model cannot be displayed retrospectively on its test data.
            future = features.loc[features.index + SECONDS[timeframe] >= report["cutoff"]]
            if not future.empty:
                scores = probabilities(future, section["model"])
                if not np.isfinite(scores).all():
                    raise ValueError("Invalid forecast")
                for time, value in zip(future.index, scores, strict=True):
                    context[str(time)]["probability"] = round(float(value), 4)
        result = {
            "state": "ok",
            "context": context,
            "status": state,
            "from": int(report["starts"][symbol]),
            "cutoff": int(report["cutoff"]),
            "periods": _periods(report, symbol),
        }
        json.dumps(result, allow_nan=False)
        return result
    except FileNotFoundError:
        return response
    except (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError) as exc:
        logger.warning("Cannot use local short research for %s %s: %s", symbol, timeframe, exc)
        return {"state": "invalid", "context": {}}
