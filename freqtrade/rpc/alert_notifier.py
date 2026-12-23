"""Browser-independent alerts. No exchange login, trading RPC or order submission."""

import argparse
import json
import logging
import os
import re
import sqlite3
import subprocess
import time
from collections.abc import Callable, Iterable, Mapping
from contextlib import closing
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from urllib.parse import urlsplit

import pandas as pd
import requests

from freqtrade.rpc.api_server.swing_alerts import (
    chart_candles,
    public_klines,
    validated_market_bars,
)
from freqtrade.rpc.chan_market import chan_snapshot
from freqtrade.strategy.chan_focus import tier
from freqtrade.strategy.chan_signals import KINDS
from freqtrade.strategy.chan_structure import LOWER, SECONDS
from freqtrade.util import dt_now


logger = logging.getLogger(__name__)
WORKER = Path(__file__).with_name("bollinger_events.mjs")
DEFAULT_DB = Path("user_data/swing_alerts_state.sqlite")
CONFIRM_TTL = 180


@dataclass(frozen=True)
class AlertEvent:
    symbol: str
    timeframe: str
    event_type: str
    bar_time: str
    price: float
    summary: str

    @property
    def text(self):
        return (
            f"[{self.symbol} {self.timeframe}] {self.summary}\n"
            f"价格 {self.price:.12g} · K 线起点 {self.bar_time}"
        )


Sender = Callable[[AlertEvent], None]


def iso_time(timestamp):
    return datetime.fromtimestamp(timestamp, UTC).isoformat().replace("+00:00", "Z")


def chan_kinds(raw):
    kinds = frozenset(part.strip().upper() for part in raw.split(",") if part.strip())
    if kinds - KINDS:
        raise ValueError("Invalid ALERT_CHAN_SIGNALS")
    return kinds


def chan_events(symbol, timeframe, bars, now, enabled):
    through = int(bars.date.iloc[-1].timestamp())
    if not enabled or not 0 <= now.timestamp() - through <= CONFIRM_TTL:
        return []
    events = []
    mode = os.getenv("ALERT_CHAN_MODE", "focus").strip().lower()
    if mode not in {"focus", "all"}:
        raise ValueError("Invalid ALERT_CHAN_MODE")
    for s in chan_snapshot(bars, timeframe, now)["chan_signals"]:
        if mode == "focus" and tier(s) != "A":
            continue
        kind = s["kind"]
        if kind not in enabled or s["confirmed_at"] != through:
            continue
        ratio = "不足" if s["area_ratio"] is None else f"{s['area_ratio']:.2f} 倍"
        summary = (
            f"缠论 {kind} · {iso_time(through)} 收盘 · 极值 {s['extreme']:.12g}"
            f" · 力度比 {ratio} · 参考失效位 {s['invalidation_price']:.12g}"
        )
        if s.get("chase_risk"):
            summary += (
                f"\n滞后偏大(偏离 {s['drift_pct']:.2%}) · 建议回踩挂单"
                f" 50%位 {s['pullback_500']:.12g}"
            )
        events.append(
            AlertEvent(
                symbol,
                timeframe,
                "chan_" + kind,
                iso_time(through - SECONDS[timeframe]),
                s["confirm_price"],
                summary,
            )
        )
    return events


def market_events(symbol: str, timeframe: str, enabled=frozenset()) -> list[AlertEvent]:
    rows = public_klines(symbol, timeframe=timeframe)
    now = pd.Timestamp(dt_now())
    bars = validated_market_bars(symbol, rows, now, timeframe)
    through = int(bars.date.iloc[-1].timestamp())
    payload = {"candles": chart_candles(bars), "through": through, "seconds": SECONDS[timeframe]}
    # Never pass webhook URLs or tokens through arguments, stdin or the child environment.
    result = subprocess.run(
        ["node", str(WORKER)],
        input=json.dumps(payload, allow_nan=False),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=10,
        check=True,
        env={k: v for k, v in os.environ.items() if k.upper() in {"PATH", "SYSTEMROOT", "WINDIR"}},
    )
    events = []
    for signal in json.loads(result.stdout):
        side = signal["side"]
        name = "顶" if side == "top" else "底"
        if signal["stage"] == "risk":
            kind = "intraday_band"
            summary = f"{name}预警 · 未收盘 · 预警位 {signal['level']:.12g}"
        else:
            # Starting the daemon at noon must not resend the previous day's close.
            if now.timestamp() - through > CONFIRM_TTL:
                continue
            kind = "confirmed"
            summary = f"{name}确认 · {iso_time(through)} 收盘 · 极值 {signal['extreme']:.12g}"
        events.append(
            AlertEvent(
                symbol,
                timeframe,
                f"{kind}_{side}",
                iso_time(signal["time"]),
                signal["price"],
                summary,
            )
        )
    events.extend(chan_events(symbol, timeframe, bars, now, enabled))
    return events


class AlertDedupStore:
    """Commit one receipt per event and channel only after the channel acknowledges it."""

    def __init__(self, db_path: Path):
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(db_path, timeout=60)
        self.conn.execute("PRAGMA journal_mode=WAL")
        # A short-lived claim keeps concurrent processes from sending the same key.
        # It is never a receipt and cannot suppress a retry after a worker crash forever.
        self.conn.execute("""
            CREATE TABLE IF NOT EXISTS sending (
                symbol TEXT, timeframe TEXT, event_type TEXT, bar_time TEXT,
                channel TEXT, expires REAL NOT NULL,
                PRIMARY KEY (symbol, timeframe, event_type, bar_time, channel)
            )
        """)
        self.conn.execute("""
            CREATE TABLE IF NOT EXISTS delivered (
                symbol TEXT NOT NULL, timeframe TEXT NOT NULL, event_type TEXT NOT NULL,
                bar_time TEXT NOT NULL, channel TEXT NOT NULL, sent_at REAL NOT NULL,
                PRIMARY KEY (symbol, timeframe, event_type, bar_time, channel)
            )
        """)

    def close(self):
        self.conn.close()

    def deliver(self, event: AlertEvent, channel: str, send: Sender) -> bool:
        key = (event.symbol, event.timeframe, event.event_type, event.bar_time, channel)
        if self.conn.execute(
            "SELECT 1 FROM delivered WHERE "
            "(symbol,timeframe,event_type,bar_time,channel)=(?,?,?,?,?)",
            key,
        ).fetchone():
            return False
        # Recheck after taking the write lock. Reserve only this channel/key, not the DB.
        now = time.time()
        expires = now + 90  # Four 8-second requests plus backoff and scheduling margin.
        with self.conn:
            self.conn.execute("DELETE FROM sending WHERE expires <= ?", (now,))
            claim = self.conn.execute(
                """INSERT OR IGNORE INTO sending SELECT ?,?,?,?,?,? WHERE NOT EXISTS (
                   SELECT 1 FROM delivered WHERE (symbol,timeframe,event_type,bar_time,channel)
                   = (?,?,?,?,?))""",
                (*key, expires, *key),
            )
        if not claim.rowcount:
            return False
        try:
            send(event)
            with self.conn:
                self.conn.execute(
                    "INSERT OR IGNORE INTO delivered VALUES (?,?,?,?,?,?)", (*key, time.time())
                )
        finally:
            with self.conn:
                self.conn.execute(
                    """DELETE FROM sending WHERE (symbol,timeframe,event_type,bar_time,channel,
                       expires)=(?,?,?,?,?,?)""",
                    (*key, expires),
                )
        return True


def post_message(url: str, kind: str, event: AlertEvent, chat_id: str = ""):
    if kind == "telegram":
        payload = {"chat_id": chat_id, "text": event.text}
    elif kind == "feishu":
        payload = {"msg_type": "text", "content": {"text": event.text}}
    elif kind == "dingtalk":
        payload = {"msgtype": "text", "text": {"content": event.text}}
    else:
        payload = {**asdict(event), "text": event.text}

    for attempt in range(4):
        try:
            response = requests.post(url, json=payload, timeout=8, allow_redirects=False)
            ok = 200 <= response.status_code < 300
            if ok and kind != "json":
                body = response.json()
                ok = (
                    isinstance(body, dict)
                    and {
                        "telegram": body.get("ok") is True,
                        "feishu": body.get("code", body.get("StatusCode")) == 0,
                        "dingtalk": body.get("errcode") == 0,
                    }[kind]
                )
            if ok:
                return
        except (requests.RequestException, ValueError):
            pass  # Underlying exceptions may include the full URL and credentials.
        if attempt < 3:
            time.sleep(2**attempt)
    raise RuntimeError(f"{kind} delivery failed after three retries")


def configured_channels(env: Mapping[str, str]) -> dict[str, Sender]:
    channels = {}
    url = env.get("ALERT_WEBHOOK_URL", "").strip()
    if url:
        target = urlsplit(url)
        host = target.hostname
        if not host or target.scheme != "https" or target.username or target.password:
            raise ValueError("ALERT_WEBHOOK_URL must be an HTTPS URL without user info")
        kind = env.get("ALERT_WEBHOOK_FORMAT", "auto").lower()
        if kind == "auto":
            if host in ("open.feishu.cn", "open.larksuite.com"):
                kind = "feishu"
            elif host == "oapi.dingtalk.com":
                kind = "dingtalk"
            else:
                kind = "json"
        if kind not in ("feishu", "dingtalk", "json"):
            raise ValueError("Invalid ALERT_WEBHOOK_FORMAT")
        channels["webhook"] = partial(post_message, url, kind)
    token = env.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat = env.get("TELEGRAM_CHAT_ID", "").strip()
    if bool(token) != bool(chat):
        raise ValueError("Set both TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID")
    if token:
        channels["telegram"] = partial(
            post_message,
            f"https://api.telegram.org/bot{token}/sendMessage",
            "telegram",
            chat_id=chat,
        )
    return channels


def dispatch_events(
    events: Iterable[AlertEvent], store: AlertDedupStore, channels: Mapping[str, Sender]
) -> tuple[int, int]:
    sent = failed = 0
    for event in events:
        for channel, send in channels.items():
            try:
                if store.deliver(event, channel, send):
                    sent += 1
                    logger.info("Delivered via %s: %s", channel, event.text)
            except (RuntimeError, sqlite3.Error) as exc:
                failed += 1
                logger.error(
                    "Delivery failed for %s %s %s via %s (%s)",
                    event.symbol,
                    event.timeframe,
                    event.event_type,
                    channel,
                    type(exc).__name__,
                )
    return sent, failed


def poll(symbols, store, channels, enabled=frozenset()):
    scanned = sent = failed = 0
    for symbol in symbols:
        for timeframe in reversed(LOWER):
            try:
                events = market_events(symbol, timeframe, enabled)
                scanned += 1
            except Exception as exc:
                logger.error("Scan failed for %s %s (%s)", symbol, timeframe, type(exc).__name__)
                failed += 1
                continue
            if not channels:
                for event in events:
                    logger.info("Preview: %s", event.text)
                continue
            delivered, errors = dispatch_events(events, store, channels)
            sent += delivered
            failed += errors
    return scanned, sent, failed


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--dry-run", action="store_true", help="Preview only, no sends or receipts")
    parser.add_argument("--interval", type=int, default=30, help="Seconds between polls")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        enabled = chan_kinds(os.getenv("ALERT_CHAN_SIGNALS", ""))
    except ValueError as exc:
        parser.error(str(exc))
    raw = os.getenv("ALERT_SYMBOLS", "BTCUSDT,ETHUSDT").upper()
    symbols = list(dict.fromkeys(re.split(r"[,\s]+", raw.strip())))
    if not all(re.fullmatch(r"[A-Z0-9]{1,20}USDT", s) for s in symbols) or args.interval <= 0:
        parser.error("Invalid ALERT_SYMBOLS or polling interval")
    try:
        channels = {} if args.dry_run else configured_channels(os.environ)
    except ValueError:
        parser.error("Invalid webhook or incomplete Telegram configuration")
    if not args.dry_run and not channels:
        parser.error("Configure a delivery channel or use --dry-run")
    with closing(AlertDedupStore(Path(":memory:") if args.dry_run else args.db)) as store:
        logger.info(
            "Starting %s for %s", "preview" if args.dry_run else "alerts", ", ".join(symbols)
        )
        try:
            while True:
                scanned, sent, failed = poll(symbols, store, channels, enabled)
                if args.once or failed:
                    logger.info("Scanned %d, delivered %d, failures %d", scanned, sent, failed)
                if args.once:
                    return int(failed > 0)
                time.sleep(args.interval)
        except KeyboardInterrupt:
            return 0
