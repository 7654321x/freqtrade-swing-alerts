"""Read-only view of the fixed 1.21 5m study; never rerun a strategy.

The local archive did not publish a cryptographic seal. These read-time pins
identify the existing, user-approved archive bytes, not an original signature.
Only public-market study records and a whitelist of simulated values are exposed.
"""

# ruff: noqa: RUF001
import hashlib
import json
from functools import lru_cache
from io import BytesIO
from itertools import pairwise
from math import isfinite
from pathlib import Path

import numpy as np
import pandas as pd

from freqtrade.rpc.quant_overlay import EXITS
from freqtrade.rpc.strategy_registry import REGISTRY
from freqtrade.rpc.strategy_replay import trade_overlay
from scripts.swing_study.metrics import account_metrics, attribution


PROJECT = Path(__file__).resolve().parents[2]
REPORTS = PROJECT / "user_data/study_reports/quant_upgrade_1224/baseline_20261224T072253803669Z"
CANDLES = PROJECT / "user_data/data/v1_23_5m"
START = int(pd.Timestamp("2025-08-13T00:00:00Z").timestamp())
END = int(pd.Timestamp("2026-12-21T00:00:00Z").timestamp())
STEP = 300
COINS = ("BTC", "ETH", "SOL", "BNB", "XRP", "DOGE", "ADA", "LINK", "LTC", "AVAX")
SYMBOLS = tuple(c + "USDT" for c in COINS)
SIZINGS = ("fixed", "fractional")
TIERS = ("maker", "mixed", "taker")
SOURCE = "1.21 baseline"
ASSUMPTIONS = (
    "495天十币连续共享账户历史回测，起始资金1000 USDT；非当前行情、非实盘订单。"
    "固定仓位150 USDT；动态仓位按入场前已知账户净值15%。"
    "按币种筛选只表示对组合收益的已平仓贡献，并非单币独立净值或回撤。"
    "组合回撤使用完整5m收盘标记净值；曲线展示UTC零点及完整区间端点，无重算策略。各成本/仓位档选择后校验对应完整流水。"
)

BASELINE_SHA256 = {
    "baseline.json": "917970a053143aa898ce2ad66817606f20a0ff44556246d987cdaa8c33b07673",
    "5m_fixed_maker_trades.json": "fe1fe26a829228871ae70f87a60d88ee4a9edc0a75e211f275b7162768c8f0aa",  # noqa: E501
    "5m_fixed_mixed_trades.json": "23296f91a7775c48a3a4365dfbd48abac43916bf6ec5fd62ad03d815844a877e",  # noqa: E501
    "5m_fixed_taker_trades.json": "f596c8fdab437b4ead4dbfea439538d700be3e7b2df38392cf6be35bc0978f2d",  # noqa: E501
    "5m_fractional_maker_trades.json": "c703baa54fe59b1bf543e119f182358e3439624e7b04ef7dca7a53dd91afc1ab",  # noqa: E501
    "5m_fractional_mixed_trades.json": "a2492a964aa34b30740b69eae2b90101f79e46fa570a6a1859006697c6837baa",  # noqa: E501
    "5m_fractional_taker_trades.json": "1ce11ee67074ae96e407c27b1b17d526cd2d7e47ed3b5412a67893cace69f7c4",  # noqa: E501
    "5m_fixed_maker_equity.csv.gz": "efb86fd305650b1959372d8a04f6d49323aa5f9137c6d9553baed6baa25de34d",  # noqa: E501
    "5m_fixed_mixed_equity.csv.gz": "cb6037062c1a9337e8fff5613be1e5950d7451c920b48f449001d20e2cf190ff",  # noqa: E501
    "5m_fixed_taker_equity.csv.gz": "7d3519bb3194e5355dfba487672c5ed5fefa9c976d037345277e52b6a18ec6e3",  # noqa: E501
    "5m_fractional_maker_equity.csv.gz": "0057794916d631462d61310e2fe04fd4e6e6eac922f58f8956b590c9a75852df",  # noqa: E501
    "5m_fractional_mixed_equity.csv.gz": "bb5acad1199fd74d653e90c97302f1b699facf4f46980516c868642d200e03a3",  # noqa: E501
    "5m_fractional_taker_equity.csv.gz": "8caf4e237f8901601313b987f40a05edb44197994eb96e688fd63e15723d58ba",  # noqa: E501
}
CANDLE_MANIFEST_SHA256 = "f0479f0ed2027d476ce0d5eddd00aa12aaa6f41dd0509ef251e1a4c3935dcd1b"


class HistoryRequestError(ValueError):
    """An unsupported symbol, variant, window or trade selection."""


class HistoryUnavailable(ValueError):
    """Missing or nonmatching archive evidence."""


def _identity(path):
    stat = path.stat()
    return (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)


def _verified(path, digest):
    # Hash the exact bytes that will be parsed; no gap between a hash pass and reread.
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != digest:
        raise HistoryUnavailable("Archive file fingerprint mismatch")
    return raw


@lru_cache(maxsize=2)
def _report(path, identity, digest):
    evidence = json.loads(_verified(path, digest))
    if (
        set(evidence["universe"]) != set(COINS)
        or pd.Timestamp(evidence["oos_start"]).timestamp() != START
        or pd.Timestamp(evidence["end"]).timestamp() != END
    ):
        raise HistoryUnavailable("Archive universe or closed interval differs")
    return evidence


def catalog():
    path = REPORTS / "baseline.json"
    _report(path, _identity(path), BASELINE_SHA256[path.name])
    return dict(
        strategy="swing_5m",
        source=SOURCE,
        start=START,
        end=END,
        symbols=list(SYMBOLS),
        sizings=list(SIZINGS),
        cost_tiers=list(TIERS),
        defaults=dict(sizing="fixed", cost_tier="mixed", symbol="ETHUSDT"),
        notes=ASSUMPTIONS,
    )


def _number(value):
    if isinstance(value, (bool, str)) or not isfinite(value):
        raise HistoryUnavailable("Invalid archived numeric value")
    return float(value)


def _near(a, b):
    return a is b if a is None or b is None else np.isclose(a, b, rtol=1e-8, atol=1e-7)


def _trade(raw, sizing, tier, n):
    coin = raw["pair"].removesuffix("/USDT:USDT")
    at, end = raw["entry_time"], raw["exit_time"]
    if (
        coin not in COINS
        or raw["pair"] != coin + "/USDT:USDT"
        or raw["timeframe"] != "5m"
        or raw["side"] not in ("long", "short")
        or not isinstance(at, int)
        or not isinstance(end, int)
        or not START <= at <= end < END
        or at % STEP
        or end - at > 4 * 3600
    ):
        raise HistoryUnavailable("Invalid archived trade identity or bounds")
    values = {
        k: _number(raw[k])
        for k in (
            "entry_price",
            "exit_price",
            "notional",
            "gross",
            "funding",
            "fees",
            "slippage",
            "net",
            "initial_stop",
            "target",
        )
    }
    if (
        min(values[k] for k in ("entry_price", "exit_price", "notional", "initial_stop", "target"))
        <= 0
        or min(values["fees"], values["slippage"]) < 0
        or not _near(
            values["net"], values["gross"] + values["funding"] - values["fees"] - values["slippage"]
        )
    ):
        raise HistoryUnavailable("Inconsistent archived trade price or cash flow")
    return dict(
        id=f"5m:{sizing}:{tier}:{n}",
        symbol=coin + "USDT",
        pair=raw["pair"],
        side=raw["side"],
        pattern=raw["pattern"],
        vol_bucket=raw["vol_bucket"],
        entry_time=at,
        exit_time=end,
        exit_reason=EXITS[raw["exit_reason"]],
        exit_reason_code=raw["exit_reason"],
        # The frozen baseline's limit_outcome uses the chosen posted limit as
        # entry_price and demands strict traversal at it. _record keeps this field.
        entry_order_type="limit",
        entry_limit_price=values["entry_price"],
        exit_order_type="market",
        stop_price=values.pop("initial_stop"),
        target_price=values.pop("target"),
        pnl_pct=100 * values["net"] / values["notional"],
        wallet_pct=100 * values["net"] / 1000,
        **values,
    )


def _contribution(rows):
    return dict(
        trades=len(rows),
        wins=sum(t["net"] > 0 for t in rows),
        losses=sum(t["net"] < 0 for t in rows),
        **{k: sum(t[k] for t in rows) for k in ("gross", "funding", "fees", "slippage", "net")},
    )


@lru_cache(maxsize=6)
def _scenario(paths, identities, digests, sizing, tier):
    report = _report(paths[0], identities[0], digests[0])
    evidence = report["results"][f"5m_{sizing}"]["base"][tier]
    raw = json.loads(_verified(paths[1], digests[1]))
    if not isinstance(raw, list):
        raise HistoryUnavailable("Archive trade ledger is not a closed list")
    rows = [_trade(t, sizing, tier, n) for n, t in enumerate(raw)]
    if any(a["exit_time"] > b["exit_time"] for a, b in pairwise(rows)):
        raise HistoryUnavailable("Archive ledger order differs")
    frame = pd.read_csv(BytesIO(_verified(paths[2], digests[2])), compression="gzip", index_col=0)
    index = pd.to_datetime(frame.index, utc=True)
    expected = pd.date_range(
        pd.Timestamp(START, unit="s", tz="UTC"), pd.Timestamp(END, unit="s", tz="UTC"), freq="5min"
    )
    if not index.equals(expected) or list(frame.columns) != ["equity"]:
        raise HistoryUnavailable("Archive equity coverage differs")
    nav = pd.Series(frame["equity"].to_numpy(float), index=index)
    if not np.isfinite(nav).all() or not _near(nav.iat[0], 1000):
        raise HistoryUnavailable("Invalid archive account")
    metrics = account_metrics(rows, nav)
    if (
        set(metrics) != set(evidence["metrics"])
        or any(not _near(v, evidence["metrics"][k]) for k, v in metrics.items())
        or not _near(nav.iat[-1], nav.iat[0] + sum(t["net"] for t in rows))
    ):
        raise HistoryUnavailable("Archive trades, portfolio and reported metrics do not reconcile")
    by_pair = attribution(rows, "pair")
    recorded = evidence["by_pair"]
    if set(by_pair) != set(recorded) or any(
        not _near(v, recorded[pair][k])
        for pair, values in by_pair.items()
        for k, v in values.items()
    ):
        raise HistoryUnavailable("Archive per-symbol contribution does not reconcile")
    # Retain original ascending IDs, present most recently closed records first.
    by_symbol = {symbol: [] for symbol in SYMBOLS}
    for row in reversed(rows):
        by_symbol[row["symbol"]].append(row)
    by_symbol["ALL"] = list(reversed(rows))
    daily = nav.iloc[::288]
    return dict(
        portfolio=evidence["metrics"],
        equity=[[int(d.timestamp()), float(v)] for d, v in daily.items()],
        rows=rows,
        by_symbol=by_symbol,
        contribution={symbol: _contribution(part) for symbol, part in by_symbol.items()},
    )


def _load_scenario(sizing, tier):
    if sizing not in SIZINGS or tier not in TIERS:
        raise HistoryRequestError("Unsupported sizing or cost tier")
    key = f"5m_{sizing}_{tier}"
    paths = tuple(
        REPORTS / name for name in ("baseline.json", f"{key}_trades.json", f"{key}_equity.csv.gz")
    )
    return _scenario(
        paths,
        tuple(_identity(x) for x in paths),
        tuple(BASELINE_SHA256[x.name] for x in paths),
        sizing,
        tier,
    )


def _filter(symbol, *, allow_all=False):
    if symbol not in SYMBOLS and not (allow_all and symbol == "ALL"):
        raise HistoryRequestError("Unsupported archive symbol")


def history(symbol, sizing, tier, page, page_size):
    _filter(symbol, allow_all=True)
    data = _load_scenario(sizing, tier)
    rows = data["by_symbol"][symbol]
    total = len(rows)
    if page < 1 or not 1 <= page_size <= 100:
        raise HistoryRequestError("Invalid archive paging parameters")
    pages = (total + page_size - 1) // page_size
    if page > max(1, pages):
        raise HistoryRequestError("Archive page out of range")
    return dict(
        source=SOURCE,
        start=START,
        end=END,
        symbol=symbol,
        sizing=sizing,
        cost_tier=tier,
        portfolio=data["portfolio"],
        contribution=data["contribution"][symbol],
        equity=data["equity"],
        page=page,
        page_size=page_size,
        total=total,
        pages=pages,
        trades=rows[(page - 1) * page_size : page * page_size],
    )


@lru_cache(maxsize=2)
def _manifest(path, identity, digest):
    m = json.loads(_verified(path, digest))
    if m["status"] != "complete" or pd.Timestamp(m["end_exclusive"]).timestamp() != END:
        raise HistoryUnavailable("Frozen candle manifest does not cover the study")
    return {row["coin"]: row for row in m["coins"]}


@lru_cache(maxsize=4)
def _candle_data(path, identity, digest, low, high, count):
    bars = pd.read_feather(BytesIO(_verified(path, digest)))
    index = pd.DatetimeIndex(bars["date"])
    if index.tz is None:
        raise HistoryUnavailable("Frozen candle time zone missing")
    expected = pd.date_range(
        pd.Timestamp(low, unit="s", tz="UTC"),
        pd.Timestamp(high - STEP, unit="s", tz="UTC"),
        freq="5min",
    )
    if len(index) != count or not np.array_equal(
        index.as_unit("ns").asi8, expected.as_unit("ns").asi8
    ):
        raise HistoryUnavailable("Frozen candle sequence or bounds differ")
    prices = bars[["open", "high", "low", "close", "volume"]].to_numpy(float)
    op, hi, lo, cl, vol = prices.T
    if (
        not np.isfinite(prices).all()
        or (lo <= 0).any()
        or (lo > np.minimum(op, cl)).any()
        or (hi < np.maximum(op, cl)).any()
        or (vol < 0).any()
    ):
        raise HistoryUnavailable("Frozen candle OHLCV is invalid")
    if low > START or high < END:
        raise HistoryUnavailable("Frozen candle file lacks study coverage")
    return prices[(START - low) // STEP : (END - low) // STEP]


def _load_market(symbol):
    manifest = CANDLES / "manifest.json"
    entry = _manifest(manifest, _identity(manifest), CANDLE_MANIFEST_SHA256)[symbol[:-4]]
    path = CANDLES / entry["coin"] / "5m.feather"
    low, high = (int(pd.Timestamp(entry[k]).timestamp()) for k in ("start", "end_exclusive"))
    return _candle_data(path, _identity(path), entry["file_sha256"], low, high, entry["bars"])


def _bucket(stamp):
    return stamp // STEP * STEP


def _window_overlay(rows, left, right):
    trades = [t for t in rows if t["entry_time"] < right and t["exit_time"] >= left]
    overlay = trade_overlay(trades, title="5m 历史归档窗口", assumptions=ASSUMPTIONS)
    overlay["drawer"]["summary"].update(net_pct=None, max_drawdown_pct=None)
    # Only genuine in-frame entry/exit markers. Never put an off-window event on the edge.
    overlay["markers"] = [
        dict(m, time=_bucket(m["time"])) for m in overlay["markers"] if left <= m["time"] < right
    ]
    overlay["lines"] = [
        dict(line, start_time=_bucket(line["start_time"]), end_time=_bucket(line["end_time"]))
        for line in overlay["lines"]
        if left <= line["start_time"] <= line["end_time"] < right
    ]
    descriptor = next(s for s in REGISTRY.catalog() if s["id"] == "swing_5m")
    # This archive preserves closed transactions, not the original rejected-signal ledger.
    descriptor["controls"] = [c for c in descriptor["controls"] if c["id"] != "vetoed"]
    return {**descriptor, "zones": [], **overlay}


def candles(symbol, sizing, tier, start, limit, trade_id):
    _filter(symbol)
    data = _load_scenario(sizing, tier)
    if not 96 <= limit <= 1000:
        raise HistoryRequestError("Invalid candle window limit")
    span = limit * STEP
    if trade_id is not None:
        # A trade ID selects an actual record in this exact variant, never a file or URI.
        if start is not None or not trade_id.startswith(f"5m:{sizing}:{tier}:"):
            raise HistoryRequestError("Trade/window selection conflicts")
        idx = trade_id.rsplit(":", 1)[-1]
        if (
            not idx.isascii()
            or not idx.isdecimal()
            or len(idx) > 8
            or int(idx) >= len(data["rows"])
        ):
            raise HistoryRequestError("Unknown archived trade")
        t = data["rows"][int(idx)]
        if t["id"] != trade_id or t["symbol"] != symbol:
            raise HistoryRequestError("Trade does not belong to selected symbol")
        center = _bucket((t["entry_time"] + t["exit_time"]) // 2)
        start = max(START, min(center - (limit // 2) * STEP, END - span))
    elif start is None:
        start = max(START, END - span)
    if start % STEP or not START <= start < END:
        raise HistoryRequestError("Archive candle start must be aligned and within closed study")
    right = min(start + span, END)
    source = _load_market(symbol)
    values = source[(start - START) // STEP : (right - START) // STEP]
    if len(values) != (right - start) // STEP:
        raise HistoryUnavailable("Requested concrete candle window is incomplete")
    return dict(
        source=SOURCE,
        symbol=symbol,
        timeframe="5m",
        seconds=STEP,
        start=START,
        end=END,
        window_start=start,
        window_end=right,
        candles=[[start + i * STEP, *bar.tolist()] for i, bar in enumerate(values)],
        selected_trade_id=trade_id,
        strategy=_window_overlay(data["by_symbol"][symbol], start, right),
    )
