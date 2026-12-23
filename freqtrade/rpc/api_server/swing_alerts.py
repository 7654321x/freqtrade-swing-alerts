"""Read-only Binance USD-M price action monitor, shared by FreqUI and the local viewer."""

import logging
from math import isfinite
from pathlib import Path
from typing import Annotated, Literal

import ccxt
import pandas as pd
from fastapi import APIRouter, Depends, HTTPException, Query, Response
from starlette.responses import FileResponse

from freqtrade.data.converter import ohlcv_to_dataframe
from freqtrade.enums import CandleType, RunMode
from freqtrade.rpc.api_server.deps import get_rpc_optional
from freqtrade.rpc.chan_market import chan_snapshot, structure_snapshot
from freqtrade.rpc.rpc import RPC
from freqtrade.rpc.swing_annotations import is_swing_market
from freqtrade.rpc.swing_research import research_snapshot
from freqtrade.strategy.chan_structure import SECONDS
from freqtrade.strategy.price_action import BAR, WARMUP, price_action_snapshot
from freqtrade.strategy.swing_entries import top_short_events
from freqtrade.util import dt_now


logger = logging.getLogger(__name__)
ui = APIRouter(include_in_schema=False)
router = APIRouter(tags=["Candle data"])
DIRECTORY = Path(__file__).parent / "ui/swing-alerts"
CHART = DIRECTORY.parent / "rule-backtest/lightweight-charts-5.2.0.mjs"


@ui.get("/swing-alerts")
def viewer():
    return FileResponse(DIRECTORY / "index.html")


@ui.get("/swing-alerts/{asset}")
def viewer_asset(asset: str):
    if asset == "chart.mjs":
        return FileResponse(CHART, media_type="text/javascript")
    files = {
        "app.js": "text/javascript",
        "signals.js": "text/javascript",
        "style.css": "text/css",
        "frequi.js": "text/javascript",
        "frequi.css": "text/css",
        "session.js": "text/javascript",
    }
    if asset not in files:
        raise HTTPException(404, "Not Found")
    return FileResponse(DIRECTORY / asset, media_type=files[asset])


def public_klines(symbol: str, limit: int = 499, *, timeframe: str = "4h") -> list:
    # Do not load a bot config, private exchange client, keys or balances.
    return ccxt.binanceusdm({"timeout": 10000}).fapiPublicGetKlines(
        {"symbol": symbol, "interval": timeframe, "limit": limit}
    )


def validated_market_bars(
    symbol: str, rows: list, now: pd.Timestamp, timeframe: str
) -> pd.DataFrame:
    # The next open proves the prior bar is complete even near a clock boundary.
    values = [[int(row[0]), *map(float, row[1:6])] for row in rows]
    interval = pd.Timedelta(seconds=SECONDS[timeframe])
    step = SECONDS[timeframe] * 1000
    if len(values) < WARMUP + 2:
        raise HTTPException(422, "当前周期的 K 线历史不足。暂时无法判断。")
    for i, (ts, o, h, low, c, volume) in enumerate(values):
        if (
            ts % step
            or (i and ts - values[i - 1][0] != step)
            or not all(map(isfinite, (o, h, low, c, volume)))
            or volume < 0
            or not 0 < low <= min(o, c) <= max(o, c) <= h
        ):
            raise HTTPException(503, "K 线不连续或价格异常。已暂停提醒。")
    bars = ohlcv_to_dataframe(
        values,
        timeframe,
        symbol,
        fill_missing=False,
        drop_incomplete=False,
        candle_type=CandleType.FUTURES,
    )
    current = bars.date.iloc[-1]
    if current != now.floor(interval):
        raise HTTPException(503, "最新 K 线尚未更新。已暂停提醒。稍后自动重试。")
    return bars


def chart_candles(bars: pd.DataFrame) -> list:
    # Keep the same visible history in the panel and the background Bollinger scan.
    return [
        [int(b.date.timestamp()), b.open, b.high, b.low, b.close, b.volume]
        for b in bars.iloc[WARMUP:].itertuples()
    ]


def snapshot(
    symbol: str,
    rows: list,
    now: pd.Timestamp,
    timeframe: str = "4h",
    structure: bool = False,
    *,
    breaches: bool = True,
    short_only: bool = False,
    quant: bool = False,
    stroke_mode: Literal["new", "classic"] = "new",
) -> dict:
    bars = validated_market_bars(symbol, rows, now, timeframe)
    interval = pd.Timedelta(seconds=SECONDS[timeframe])
    current = bars.date.iloc[-1]
    signals, pending = price_action_snapshot(bars, as_of=now, interval=interval)
    shorts = top_short_events(bars, signals, as_of=now, interval=interval)
    base = {
        "symbol": symbol,
        "timeframe": timeframe,
        "seconds": SECONDS[timeframe],
        "as_of": int(now.timestamp()),
        "closed_through": int(current.timestamp()),
        "top_shorts": shorts[-1:] if short_only else shorts,
    }
    # The other four summary tiles need no sub-bars, oscillators or raw history.
    if short_only:
        if structure:
            chan = chan_snapshot(bars, timeframe, now, stroke_mode=stroke_mode)
            base.update(chan_signals=chan["chan_signals"][-1:], chan_position=chan["chan_position"])
        return base
    if quant:
        if timeframe == "5m":
            from freqtrade.rpc.quant_overlay import build_quant_5m_overlay

            hourly = validated_market_bars(symbol, public_klines(symbol, timeframe="1h"), now, "1h")
            base["quant_overlay"] = build_quant_5m_overlay(bars, hourly, now)
        else:
            base["quant_overlay"] = {"supported": False, "message": "量化复盘仅支持 5m 周期"}
    preview = None
    if timeframe == "4h" and not pending.empty:
        candidate = pending.iloc[0]
        preview = {
            "time": int(current.timestamp()),
            "side": candidate.side,
            "price": float(candidate.price),
            "deep": bool(candidate.deep),
        }
    return {
        **(
            structure_snapshot(
                symbol, timeframe, bars, now, breaches=breaches, stroke_mode=stroke_mode
            )
            if structure or timeframe != "4h"
            else {}
        ),
        **base,
        "research": research_snapshot(symbol, timeframe, bars, shorts, base["as_of"]),
        "preview": preview,
        "candles": chart_candles(bars),
        "alerts": [
            {
                "time": int(s.date.timestamp()),
                "closed_at": int(s.closed_at.timestamp()),
                "side": s.side,
                "pattern": s.pattern,
                "price": s.price,
                "extreme": s.extreme,
                "reference": s.reference,
                "unit": s.unit,
                "deep": s.deep,
            }
            for s in signals.itertuples()
            if timeframe == "4h"
        ],
    }


def monitor_snapshot(
    symbol: str,
    rpc: RPC | None,
    timeframe: str = "4h",
    structure: bool = False,
    *,
    breaches: bool = True,
    short_only: bool = False,
    quant: bool = False,
    stroke_mode: Literal["new", "classic"] = "new",
) -> dict:
    """Use the paper bot's actual closed candles. Only fetch the live bar separately."""
    if timeframe != "4h":
        rows = public_klines(symbol, timeframe=timeframe)
        return snapshot(
            symbol,
            rows,
            pd.Timestamp(dt_now()),
            timeframe,
            structure=structure,
            breaches=breaches,
            short_only=short_only,
            quant=quant,
            stroke_mode=stroke_mode,
        )
    pair = symbol.removesuffix("USDT") + "/USDT:USDT"
    bot = rpc._freqtrade if rpc is not None else None
    if not (
        bot is not None
        and bot.config.get("dry_run") is True
        and bot.config.get("runmode") == RunMode.DRY_RUN
        and is_swing_market(bot.config, pair, bot.config.get("timeframe", ""))
        and pair in bot.active_pair_whitelist
    ):
        return snapshot(
            symbol,
            public_klines(symbol),
            pd.Timestamp(dt_now()),
            structure=structure,
            breaches=breaches,
            short_only=short_only,
            quant=quant,
            stroke_mode=stroke_mode,
        )

    live = public_klines(symbol, limit=2)
    now = pd.Timestamp(dt_now())
    bars, analyzed = bot.dataprovider.get_analyzed_dataframe(pair, "4h")
    if bars.empty or len(live) != 2 or bars.date.iloc[-1] != now.floor(BAR) - BAR:
        raise HTTPException(503, "等待模拟机器人更新 4 小时收盘行情。已暂停提醒。")
    columns = ["date", "open", "high", "low", "close", "volume"]
    rows = [
        [int(date.timestamp()) * 1000, *prices]
        for date, *prices in bars[columns].tail(498).itertuples(index=False, name=None)
    ]
    if int(live[0][0]) != rows[-1][0] or list(map(float, live[0][1:5])) != rows[-1][1:5]:
        raise HTTPException(503, "机器人与币安最近收盘行情不一致。已暂停提醒。")
    result = snapshot(
        symbol,
        [*rows, live[-1]],
        now,
        structure=structure,
        breaches=breaches,
        short_only=short_only,
        quant=quant,
        stroke_mode=stroke_mode,
    )
    result["paper_bot"] = {
        "state": str(bot.state),
        "strategy": bot.config["strategy"],
        "analyzed_at": int(analyzed.timestamp()),
    }
    return result


@router.get("/swing-alerts")
def swing_alerts(
    response: Response,
    symbol: Annotated[str, Query(pattern=r"^[A-Z0-9]{1,20}USDT$")] = "ETHUSDT",
    timeframe: Literal["1d", "4h", "1h", "15m", "5m"] = "4h",
    structure: bool = False,
    rpc: RPC | None = Depends(get_rpc_optional),
    breaches: bool = True,
    short_only: bool = False,
    quant: bool = False,
    stroke_mode: Literal["new", "classic"] = "new",
):
    response.headers["Cache-Control"] = "no-store"
    try:
        return monitor_snapshot(
            symbol,
            rpc,
            timeframe,
            structure,
            breaches=breaches,
            short_only=short_only,
            quant=quant,
            stroke_mode=stroke_mode,
        )
    except ccxt.BadSymbol as error:
        raise HTTPException(404, "币安 U 本位合约中未找到这个代码。") from error
    except (ccxt.BaseError, ValueError, TypeError, IndexError) as error:
        logger.warning("%s candles unavailable for %s: %s", timeframe, symbol, error)
        raise HTTPException(502, "未能获取有效的币安行情。稍后自动重试。") from error
