"""Fixed-path read-only replay of predeclared v1.22 research ledgers, never live orders."""

# Display strings intentionally use full-width Chinese punctuation.
# ruff: noqa: RUF001
import hashlib
import json
import math
import re
from functools import lru_cache
from numbers import Integral
from pathlib import Path
from tempfile import NamedTemporaryFile

from freqtrade.rpc.strategy_replay import trade_overlay, transaction_fields
from freqtrade.strategy.chan_structure import SECONDS


REPORTS = Path(__file__).resolve().parents[2] / "user_data" / "study_reports"
FILENAME = "v1_22_chart_receipt.json"
SCHEMA = "swing-alerts.v1.22.closed-ledgers/1"
COINS = frozenset("BTC ETH SOL BNB XRP DOGE ADA LINK LTC AVAX".split())
VIEWS = {
    ("funding_reversal", "1h"): ("funding_reversal_1h", "资金费率反转 1h，风险 0.75%"),
    ("funding_reversal", "4h"): ("funding_reversal_4h", "资金费率反转 4h，风险 0.75%"),
    ("cs_momentum", "1d"): ("cs_neutral_1d", "B1 强弱中性轮动，目标名义杠杆 1.5 倍"),
    ("cs_momentum", "4h"): ("cs_regime_4h_1d", "B2 顺势轮动，震荡时半仓中性，目标名义杠杆 1.5 倍"),
}
KEYS = frozenset(name for name, _ in VIEWS.values())


def _symbol(value):
    if not isinstance(value, str):
        raise ValueError("Expected a research perpetual symbol")
    coin = value.removesuffix("/USDT:USDT").removesuffix("USDT")
    if coin not in COINS or value not in (coin, coin + "USDT", coin + "/USDT:USDT"):
        raise ValueError("Not a research perpetual")
    return coin + "USDT"


def _number(value, *, positive=False):
    if isinstance(value, (str, bool)) or value is None:
        raise ValueError("Expected a numeric ledger value")
    value = float(value)
    if not math.isfinite(value) or (positive and value <= 0):
        raise ValueError("Invalid numeric ledger value")
    return value


def _stamp(value):
    if isinstance(value, bool) or not isinstance(value, Integral) or value <= 0:
        raise ValueError("Expected UTC Unix seconds")
    return int(value)


def _trade(item, start, end):
    # Whitelist the displayed fields; unrelated private study/config data never leaves the service.
    at, closed = _stamp(item["entry_time"]), _stamp(item["exit_time"])
    side, reason = item["side"], item["exit_reason"]
    if not start <= at <= closed <= end or at >= end or side not in ("long", "short"):
        raise ValueError("Invalid closed trade or ledger bounds")
    if not isinstance(reason, str) or not reason or len(reason) > 96:
        raise ValueError("Invalid exit reason")
    if closed == end and reason != "terminal":
        raise ValueError("Only terminal close may land on exclusive end")
    row = {
        "pair": _symbol(item["pair"]),
        "side": side,
        "entry_time": at,
        "exit_time": closed,
        "entry_price": _number(item["entry_price"], positive=True),
        "exit_price": _number(item["exit_price"], positive=True),
        "last_exit_price": _number(item.get("last_exit_price", item["exit_price"]), positive=True),
        "first_entry_price": _number(
            item.get("first_entry_price", item["entry_price"]), positive=True
        ),
        "exit_reason": reason,
        "notional": _number(item["notional"], positive=True),
        "net": _number(item["net"]),
    }
    if item.get("partial_time") is not None or item.get("partial_price") is not None:
        row["partial_time"] = _stamp(item["partial_time"])
        row["partial_price"] = _number(item["partial_price"], positive=True)
        if not at <= row["partial_time"] <= closed or "last_exit_price" not in item:
            raise ValueError("Partial fill needs its own and final fill information")
    if item.get("initial_stop") is not None:
        row["initial_stop"] = _number(item["initial_stop"], positive=True)
    return row


def _payload(lock_id, start, end, ledgers):
    if not isinstance(lock_id, str) or not re.fullmatch(r"[a-f0-9]{64}", lock_id):
        raise ValueError("Invalid research protocol lock")
    start, end = _stamp(start), _stamp(end)
    if start >= end or not isinstance(ledgers, dict) or set(ledgers) != KEYS:
        raise ValueError("Expected complete predeclared v1.22 chart cohort")
    rows = {}
    for key, trades in ledgers.items():
        if not isinstance(trades, list):
            raise ValueError("Expected closed trade ledger")
        rows[key] = sorted((_trade(t, start, end) for t in trades), key=lambda r: r["exit_time"])
    return dict(schema=SCHEMA, lock_id=lock_id, cost="mixed", start=start, end=end, ledgers=rows)


def _digest(payload):
    data = json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(data.encode()).hexdigest()


def emit_chart_receipt(path, *, lock_id, start, end, ledgers):
    """Called once by the local evaluator; the web request path never calls this function."""
    payload = _payload(lock_id, start, end, ledgers)
    document = {"sha256": _digest(payload), "payload": payload}
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(
        mode="w", encoding="utf-8", delete=False, dir=path.parent, suffix=".tmp"
    ) as out:
        tmp = Path(out.name)
        try:
            json.dump(document, out, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        except BaseException:
            out.close()
            tmp.unlink(missing_ok=True)
            raise
    try:
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


@lru_cache(maxsize=2)
def _load_verified(paths, identity):
    # Atomic file replacement invalidates this cache; no timer or unbounded request-time rereads.
    receipt, protocol, completed = (json.loads(p.read_text(encoding="utf-8")) for p in paths)
    p = receipt["payload"]
    if (
        p["schema"] != SCHEMA
        or p["cost"] != "mixed"
        or protocol["lock_id"] != p["lock_id"]
        or completed["status"] != "COMPLETE"
        or completed["lock_id"] != p["lock_id"]
        or receipt["sha256"] != _digest(p)
    ):
        raise ValueError("v1.22 receipt binding failed")
    return _payload(p["lock_id"], p["start"], p["end"], p["ledgers"])


def study_overlay(ctx, strategy):
    key, label = VIEWS[strategy, ctx.timeframe]
    title = f"1.22 离线研究 · {label}"
    assumptions = (
        "研究回放，非实时信号。展示 Mixed 成本、历史资金费的已平仓成交；"
        "图上标记为首次开仓和末次平仓价，列表为成交均价；盈亏按单笔入场名义金额计算。"
        "单币窗口不代表十币组合的收益或回撤。"
    )
    if strategy == "cs_momentum":
        assumptions += f"日线排名决策、小时成交模拟；当前按 {ctx.timeframe} K 线显示成交位置。"

    def empty(message):
        return trade_overlay(
            [], title=title, assumptions=assumptions, message=message, available=False
        )

    if ctx.cost_tier != "mixed":
        return empty("此视图仅发布预先指定的 Mixed 成交记录；其他成本档请查实验报告。")
    if ctx.symbol not in {coin + "USDT" for coin in COINS}:
        return empty("该合约不在本次十币种研究范围内。")
    paths = (
        REPORTS / FILENAME,
        REPORTS / "v1_22/protocol_lock.json",
        REPORTS / "v1_22/sealed_result.json",
    )
    try:
        identity = tuple((s.st_ino, s.st_size, s.st_mtime_ns) for s in (p.stat() for p in paths))
        data = _load_verified(paths, identity)
    except FileNotFoundError:
        return empty("尚无完整的 1.22 封印研究收据，不能核实成交。")
    except (OSError, TypeError, ValueError, KeyError, AttributeError, OverflowError):
        return empty("1.22 研究收据无法核验，不能显示成交；请核对本次实验产物。")

    step = SECONDS[ctx.timeframe]
    left = max(data["start"], int(ctx.bars.date.iat[0].timestamp()))
    # Only publish decisions bound to fully closed chart candles within the requested window.
    right = min(
        data["end"],
        int(ctx.as_of.timestamp()) // step * step,
        int(ctx.bars.date.iat[-1].timestamp()) + step,
    )
    if left >= right:
        return empty("当前图表与研究历史没有已收盘的重叠区间。")

    return _render_window(data, ctx, key, title, assumptions, step, left, right)


def _render_window(data, ctx, key, title, assumptions, step, left, right):
    rendered = []
    raw_by_id = {}
    for i, t in enumerate(data["ledgers"][key]):
        exit_at = min(t["exit_time"], data["end"] - 1)
        if t["pair"] != ctx.symbol or not left <= t["entry_time"] <= exit_at < right:
            continue
        tid = f"{key}:{i}"
        trade = dict(
            id=tid,
            side=t["side"],
            entry_time=t["entry_time"],
            exit_time=t["exit_time"],
            entry_price=t["entry_price"],
            entry_order_type="limit" if key.startswith("funding_reversal_") else "market",
            exit_order_type="market",
            exit_price=t["exit_price"],
            exit_reason=t["exit_reason"],
            pnl_pct=100 * t["net"] / t["notional"],
            wallet_pct=100 * t["net"] / 1000,
        )
        if "initial_stop" in t:
            trade["stop_price"] = t["initial_stop"]
        raw_by_id[tid] = t
        rendered.append(trade)
    message = "" if rendered else "当前窗口内没有完整开仓并平仓的研究成交，不代表全期无交易。"
    overlay = trade_overlay(rendered, title=title, assumptions=assumptions, message=message)
    # Never infer whole-portfolio return or drawdown from a single displayed symbol.
    overlay["drawer"]["summary"].update(net_pct=None, max_drawdown_pct=None)

    def bucket(ts):
        return min(ts, data["end"] - 1) // step * step

    for marker in list(overlay["markers"]):
        raw = raw_by_id[marker["trade_id"]]
        marker["time"] = bucket(marker["time"])
        if marker["kind"] == "entry":
            marker["price"] = raw["first_entry_price"]
        if marker["kind"] == "exit":
            marker["price"] = raw["last_exit_price"]
            if "partial_time" in raw:
                overlay["markers"].append(
                    dict(
                        id=f"{marker['trade_id']}:partial",
                        trade_id=marker["trade_id"],
                        kind="exit",
                        side=raw["side"],
                        label="部分止盈",
                        control="trades",
                        time=bucket(raw["partial_time"]),
                        price=raw["partial_price"],
                        **transaction_fields(
                            raw["side"],
                            "exit",
                            order_type="limit" if key.startswith("funding_reversal_") else None,
                            limit_price=raw["partial_price"],
                        ),
                    )
                )
    for line in overlay["lines"]:
        line["start_time"], line["end_time"] = bucket(line["start_time"]), bucket(line["end_time"])
        if line["id"].endswith(":path"):
            raw = raw_by_id[line["trade_id"]]
            line["start_price"], line["end_price"] = (
                raw["first_entry_price"],
                raw["last_exit_price"],
            )
    return overlay
