"""Read-only v1.23 weekly historical trade events, bound to the sealed experiment."""

# ruff: noqa: RUF001
import hashlib
import json
import math
import re
from datetime import UTC, datetime
from functools import lru_cache
from pathlib import Path
from tempfile import NamedTemporaryFile

from freqtrade.rpc.strategy_replay import trade_overlay, transaction_fields
from freqtrade.rpc.study_receipt import COINS, _number, _stamp, _symbol
from freqtrade.strategy.chan_structure import SECONDS


REPORTS = Path(__file__).resolve().parents[2] / "user_data" / "study_reports" / "v1_23_weekly"
FILENAME = "chart_receipt.json"
SCHEMA = "swing-alerts.v1.23.weekly-closed-events/1"
TIERS = frozenset(("mixed", "taker"))
ENTRY = frozenset(("entry_limit", "entry_timeout", "entry_market"))
UPDATES = frozenset(("breakeven_update", "trail_update"))
FILLS = ENTRY | {
    "rebalance_resize",
    "rebalance_exit",
    "regime_exit",
    "risk_resize",
    "initial_stop",
    "gap_stop",
    "partial_tp",
    "trail",
    "end_of_study",
}


def _encoded(data):
    return json.dumps(
        data, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":")
    ).encode("utf-8")


def _digest(data):
    return hashlib.sha256(_encoded(data)).hexdigest()


def _same(a, b):
    return math.isclose(a, b, rel_tol=1e-10, abs_tol=1e-12)


def _event(raw, trade):
    time, reason = _stamp(raw["time"]), raw["reason"]
    delta = _number(raw["qty_delta"])
    if (
        not trade["entry_time"] <= time <= trade["exit_time"]
        or _symbol(raw["pair"]) != trade["pair"]
        or raw["side"] != trade["side"]
    ):
        raise ValueError("Event outside its closed position")
    event = dict(time=time, pair=trade["pair"], side=trade["side"], reason=reason, qty_delta=delta)
    if reason in UPDATES:
        if delta != 0 or raw.get("price") is not None:
            raise ValueError("Stop state changes must not masquerade as fills")
    elif reason in FILLS and delta != 0:
        event["price"] = _number(raw["price"], positive=True)
    else:
        raise ValueError("Unknown weekly ledger event or quantity")
    for name in ("stop_price", "tp_price"):
        if raw.get(name) is not None:
            event[name] = _number(raw[name], positive=True)
    if reason in UPDATES and "stop_price" not in event:
        raise ValueError("Missing effective protection price")
    return event


def _episode(raw, start, end):
    at, closed = _stamp(raw["entry_time"]), _stamp(raw["exit_time"])
    side, reason = raw["side"], raw["exit_reason"]
    if not start <= at <= closed <= end or at >= end or side not in ("long", "short"):
        raise ValueError("Invalid weekly closed position bounds")
    if reason not in FILLS or (closed == end and reason != "end_of_study"):
        raise ValueError("Invalid terminal close")
    row = dict(
        pair=_symbol(raw["pair"]),
        side=side,
        entry_time=at,
        exit_time=closed,
        exit_reason=reason,
        net=_number(raw["net"]),
    )
    for name in (
        "entry_price",
        "exit_price",
        "first_entry_price",
        "last_exit_price",
        "notional",
        "initial_stop_price",
        "initial_tp_price",
        "last_stop_price",
    ):
        row[name] = _number(raw[name], positive=True)
    sign = 1 if side == "long" else -1
    if (
        sign * (row["first_entry_price"] - row["initial_stop_price"]) <= 0
        or sign * (row["initial_tp_price"] - row["first_entry_price"]) <= 0
    ):
        raise ValueError("Protection or take profit on wrong side of entry")
    if not isinstance(raw["events"], list):
        raise ValueError("Missing per-position event ledger")
    events = [_event(e, row) for e in raw["events"]]
    fills = [e for e in events if e["qty_delta"] != 0]
    _check_open_close(row, events, fills)
    partial = _check_event_order(row, events, fills, sign)
    _check_partial(raw, events, partial)
    row["events"] = events
    return row


def _check_open_close(row, events, fills):
    if (
        len(fills) < 2
        or events[0] is not fills[0]
        or fills[0]["reason"] not in ENTRY
        or fills[0]["qty_delta"] <= 0
        or fills[0]["time"] != row["entry_time"]
        or not _same(fills[0]["price"], row["first_entry_price"])
        or not _same(fills[0].get("stop_price", 0), row["initial_stop_price"])
        or not _same(fills[0].get("tp_price", 0), row["initial_tp_price"])
        or events[-1] is not fills[-1]
        or fills[-1]["qty_delta"] >= 0
        or fills[-1]["time"] != row["exit_time"]
        or fills[-1]["reason"] != row["exit_reason"]
        or not _same(fills[-1]["price"], row["last_exit_price"])
    ):
        raise ValueError("Opening/closing fills and protection must match episode")


def _check_event_order(row, events, fills, sign):
    last, quantity, stop = row["entry_time"], 0.0, row["initial_stop_price"]
    tolerance = max(abs(e["qty_delta"]) for e in fills) * 1e-8
    partial = None
    for event in events:
        if event["time"] < last:
            raise ValueError("Out-of-order position events")
        last = event["time"]
        quantity += event["qty_delta"]
        if quantity < -tolerance or (quantity <= 0 and event is not events[-1]):
            raise ValueError("Position events do not conserve open quantity")
        if "stop_price" in event:
            nxt = event["stop_price"]
            if sign * (nxt - stop) < -1e-10 * stop:
                raise ValueError("Protection unexpectedly loosened")
            if not _same(stop, nxt) and event["reason"] not in UPDATES:
                raise ValueError("Effective protection changed without a state event")
            stop = nxt
        if event["reason"] == "partial_tp":
            if partial is not None or event["qty_delta"] >= 0:
                raise ValueError("Unexpected partial TP event")
            partial = event
        if event["reason"] == "breakeven_update" and (
            partial is None or event["time"] != partial["time"]
        ):
            raise ValueError("Breakeven timestamp has no triggering TP")
        if event["reason"] == "trail_update" and partial is None:
            raise ValueError("Trailing activated before half TP")
    if abs(quantity) > tolerance or not _same(stop, row["last_stop_price"]):
        raise ValueError("Non-closing or inconsistent protection ledger")
    return partial


def _check_partial(raw, events, partial):
    if partial:
        if not any(e["reason"] == "breakeven_update" for e in events):
            raise ValueError("Half TP missing protective update")
        if raw.get("partial_time") is not None and _stamp(raw["partial_time"]) != partial["time"]:
            raise ValueError("Partial TP receipt timestamp differs from fill")
        if raw.get("partial_price") is not None and not _same(
            _number(raw["partial_price"], positive=True), partial["price"]
        ):
            raise ValueError("Partial TP receipt price differs from fill")
    elif raw.get("partial_time") is not None or raw.get("partial_price") is not None:
        raise ValueError("Partial TP claimed without fill event")


def _payload(lock_id, start, end, ledgers):
    if not isinstance(lock_id, str) or not re.fullmatch(r"[a-f0-9]{64}", lock_id):
        raise ValueError("Invalid weekly study lock")
    start, end = _stamp(start), _stamp(end)
    if start >= end or not isinstance(ledgers, dict) or set(ledgers) != TIERS:
        raise ValueError("Weekly receipt requires fixed 1.0x Mixed and Taker ledgers")
    rows = {}
    for key, trades in ledgers.items():
        if not isinstance(trades, list):
            raise ValueError("Expected closed episodes")
        # Only an actual closed receipt, never signals or unfinished positions.
        episodes = sorted((_episode(t, start, end) for t in trades), key=lambda e: e["exit_time"])
        seen = {}
        for row in episodes:
            if row["entry_time"] < seen.get(row["pair"], start):
                raise ValueError("Overlapping weekly episodes")
            seen[row["pair"]] = row["exit_time"]
        rows[key] = episodes
    return dict(
        schema=SCHEMA,
        lock_id=lock_id,
        strategy="cs_regime_weekly",
        leverage=1.0,
        start=start,
        end=end,
        ledgers=rows,
    )


def emit_weekly_receipt(path, *, lock_id, start, end, ledgers):
    """Publish one predeclared 1.0x chart receipt during the evaluator's sealed run."""
    payload = _payload(lock_id, start, end, ledgers)
    content = _encoded({"sha256": _digest(payload), "payload": payload})
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete=False, suffix=".tmp") as file:
        tmp = Path(file.name)
        try:
            file.write(content)
        except BaseException:
            file.close()
            tmp.unlink(missing_ok=True)
            raise
    try:
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)
    return hashlib.sha256(content).hexdigest()


@lru_cache(maxsize=2)
def _load_verified(paths, identity):
    content = paths[0].read_bytes()
    receipt = json.loads(content)
    protocol, completed = (json.loads(p.read_text(encoding="utf-8")) for p in paths[1:])
    data = receipt["payload"]
    lock = data["lock_id"]
    if (
        data["schema"] != SCHEMA
        or data["strategy"] != "cs_regime_weekly"
        or data["leverage"] != 1.0
        or receipt["sha256"] != _digest(data)
        or protocol["lock_id"] != lock
        or _digest(protocol["protocol"]) != lock
        or completed["status"] != "COMPLETE"
        or completed["lock_id"] != lock
        or completed["chart_sha256"] != hashlib.sha256(content).hexdigest()
    ):
        raise ValueError("Weekly receipt binding failed")
    # Normalization must roundtrip the whitelist. Preserve actual event order.
    return _payload(lock, data["start"], data["end"], data["ledgers"])


def weekly_overlay(ctx):
    cost = ctx.cost_tier
    title = f"1.23 周频离线研究 · 1.0x {cost.title()}"
    assumptions = (
        "研究回放，非实时信号。目标名义杠杆 1.0x；图中仅发布封印实验的实际已平仓模拟成交。"
        "Mixed 为默认参照，Taker 为主裁决。选中交易可核对首次入场、"
        "初始止损、半仓止盈和实际移动止损；"
        "日线/4H 将 5 分钟执行事件归至所在 K 线，不推算新挂单。"
        "列表是成交均价，单币窗口不代表组合收益。"
    )

    def empty(message):
        return trade_overlay(
            [], title=title, assumptions=assumptions, message=message, available=False
        )

    if cost not in TIERS:
        return empty("此视图仅发布预先指定的 Mixed / Taker 成交；其他成本请查报告。")
    if ctx.symbol not in {coin + "USDT" for coin in COINS}:
        return empty("该合约不在十币种周频研究范围。")
    paths = (REPORTS / FILENAME, REPORTS / "protocol_lock.json", REPORTS / "sealed_result.json")
    try:
        identity = tuple((s.st_ino, s.st_size, s.st_mtime_ns) for s in (p.stat() for p in paths))
        data = _load_verified(paths, identity)
    except FileNotFoundError:
        return empty("尚无已完成且通过核验的周频封印收据，不能核实成交。")
    except (OSError, TypeError, ValueError, KeyError, AttributeError, OverflowError):
        return empty("周频研究收据无法核验，不能显示成交。")
    step = SECONDS[ctx.timeframe]
    candles = ctx.snapshot["candles"]
    left = max(data["start"], candles[0][0])
    right = min(data["end"], int(ctx.as_of.timestamp()) // step * step, candles[-1][0] + step)
    if left >= right:
        return empty("当前图表与周频研究历史没有已收盘的重叠区间。")

    assumptions += (
        " 研究截止 "
        + datetime.fromtimestamp(data["end"], UTC).strftime("%Y-%m-%d %H:%M UTC")
        + "（末端不含）；之后不产生研究成交。"
    )
    return _render(data, cost, ctx.symbol, step, left, right, title, assumptions)


def _render(data, cost, symbol, step, left, right, title, assumptions):
    rows = {}
    trades = []
    for i, row in enumerate(data["ledgers"][cost]):
        final = min(row["exit_time"], data["end"] - 1)
        if row["pair"] != symbol or not left <= row["entry_time"] <= final < right:
            continue
        tid = f"weekly:{cost}:{i}"
        rows[tid] = row
        entry_event = row["events"][0]  # receipt verifies the initial fill/reason
        trades.append(
            dict(
                id=tid,
                side=row["side"],
                entry_time=row["entry_time"],
                exit_time=row["exit_time"],
                entry_price=row["entry_price"],
                # The archived weekly simulator fills entry_limit at the posted
                # price (no improvement), unlike the timeout/market executions.
                entry_order_type="limit" if entry_event["reason"] == "entry_limit" else "market",
                **(
                    {"entry_limit_price": entry_event["price"]}
                    if entry_event["reason"] == "entry_limit"
                    else {}
                ),
                exit_order_type="market",
                exit_price=row["exit_price"],
                exit_reason=row["exit_reason"],
                pnl_pct=100 * row["net"] / row["notional"],
                wallet_pct=100 * row["net"] / 1000,
            )
        )
    message = "" if trades else "当前窗口没有完整开仓并平仓的研究成交，不代表全期无交易。"
    overlay = trade_overlay(trades, title=title, assumptions=assumptions, message=message)
    overlay["drawer"]["summary"].update(net_pct=None, max_drawdown_pct=None)

    def bucket(ts):
        return min(ts, data["end"] - 1) // step * step

    for marker in overlay["markers"]:
        raw = rows[marker["trade_id"]]
        marker["time"] = bucket(marker["time"])
        marker["price"] = (
            raw["first_entry_price"] if marker["kind"] == "entry" else raw["last_exit_price"]
        )
    for line in overlay["lines"]:
        raw = rows[line["trade_id"]]
        line.update(
            start_time=bucket(raw["entry_time"]),
            end_time=bucket(raw["exit_time"]),
            start_price=raw["first_entry_price"],
            end_price=raw["last_exit_price"],
        )

    def line(tid, key, at, end, price, final_price, color, label="", dash=False):
        overlay["lines"].append(
            dict(
                id=f"{tid}:{key}",
                trade_id=tid,
                control="tradeLevels",
                selected_only=True,
                label=label,
                color=color,
                dash=dash,
                start_time=bucket(at),
                end_time=bucket(end),
                start_price=price,
                end_price=final_price,
            )
        )

    for trade in trades:
        _add_trade_levels(trade, rows[trade["id"]], overlay, bucket, line)
    return overlay


def _add_trade_levels(trade, row, overlay, bucket, line):
    tid = trade["id"]
    at, end = row["entry_time"], row["exit_time"]
    entry, initial, target = (
        row["first_entry_price"],
        row["initial_stop_price"],
        row["initial_tp_price"],
    )
    trade.update(stop_price=initial, target_price=target)
    partial = next((e for e in row["events"] if e["reason"] == "partial_tp"), None)
    line(tid, "entry-price", at, end, entry, entry, "#557b9d", f"入场 {entry:.6g}", True)
    line(
        tid,
        "half-tp",
        at,
        partial["time"] if partial else end,
        target,
        target,
        "#008c76",
        f"半仓止盈 {target:.6g}",
        True,
    )
    if partial:
        overlay["markers"].append(
            dict(
                id=f"{tid}:partial",
                trade_id=tid,
                kind="exit",
                side=row["side"],
                label="半仓止盈",
                control="trades",
                time=bucket(partial["time"]),
                price=partial["price"],
                **transaction_fields(
                    row["side"], "exit", order_type="limit", limit_price=partial["price"]
                ),
            )
        )
    updates = []
    stop = initial
    for event in row["events"]:
        if event["reason"] in UPDATES:
            price = event["stop_price"]
            if not _same(price, stop):
                updates.append(event)
                stop = price
    stop = initial
    line(
        tid,
        "initial-stop",
        at,
        updates[0]["time"] if updates else end,
        initial,
        initial,
        "#c43850",
        f"初始止损 {initial:.6g}",
        True,
    )
    for i, event in enumerate(updates):
        at, nxt = event["time"], event["stop_price"]
        line(tid, f"stop-step:{i}", at, at, stop, nxt, "#c43850")
        following = updates[i + 1]["time"] if i + 1 < len(updates) else end
        label = "保本" if event["reason"] == "breakeven_update" else "移动止损"
        line(
            tid,
            f"stop:{i}",
            at,
            following,
            nxt,
            nxt,
            "#c43850",
            f"{label} {nxt:.6g}" if i == 0 or i == len(updates) - 1 else "",
        )
        stop = nxt
