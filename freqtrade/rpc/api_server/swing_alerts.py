"""Read-only Binance USD-M price action monitor, shared by FreqUI and the local viewer."""

import logging
import re
from copy import deepcopy
from functools import lru_cache
from ipaddress import ip_address
from pathlib import Path
from typing import Annotated, Literal

import ccxt
import pandas as pd
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from starlette.responses import FileResponse

from freqtrade.data.converter import ohlcv_to_dataframe
from freqtrade.enums import CandleType, RunMode
from freqtrade.rpc import swing_history
from freqtrade.rpc.api_server.deps import get_config, get_rpc_optional
from freqtrade.rpc.chan_market import (
    chan_snapshot,
    hierarchy_snapshot,
    live_macd_preview,
    structure_snapshot,
)
from freqtrade.rpc.rpc import RPC
from freqtrade.rpc.strategy_registry import REGISTRY, OverlayContext
from freqtrade.rpc.swing_annotations import is_swing_market
from freqtrade.rpc.swing_market_context import period_context
from freqtrade.rpc.swing_market_data import (
    InvalidCandleSequence,
    PublicWindow,
    live_klines,
    market_values,
    public_tickers,
)
from freqtrade.rpc.swing_research import research_snapshot
from freqtrade.strategy.chan_structure import SECONDS
from freqtrade.strategy.market_indicators import market_indicator_rows
from freqtrade.strategy.price_action import BAR, WARMUP, price_action_snapshot
from freqtrade.strategy.swing_5m_core import CostTier
from freqtrade.strategy.swing_entries import top_short_events
from freqtrade.util import dt_now


logger = logging.getLogger(__name__)
ui = APIRouter(include_in_schema=False)
router = APIRouter(tags=["Candle data"])
DIRECTORY = Path(__file__).parent / "ui/swing-alerts"
CHART = DIRECTORY.parent / "rule-backtest/lightweight-charts-5.2.0.mjs"
EXTENDED_CHAN_LIMIT = 1500


@ui.get("/swing-alerts")
def viewer():
    return FileResponse(DIRECTORY / "index.html")


@ui.get("/swing-alerts/history")
def history_viewer():
    return FileResponse(DIRECTORY / "history.html")


@ui.get("/swing-alerts/{asset}")
def viewer_asset(asset: str):
    if asset == "chart.mjs":
        return FileResponse(CHART, media_type="text/javascript")
    files = {
        "app.js": "text/javascript",
        "signals.js": "text/javascript",
        "indicators.js": "text/javascript",
        "style.css": "text/css",
        "frequi.js": "text/javascript",
        "frequi.css": "text/css",
        "session.js": "text/javascript",
        "history.js": "text/javascript",
        "history.css": "text/css",
    }
    if asset not in files:
        raise HTTPException(404, "Not Found")
    return FileResponse(DIRECTORY / asset, media_type=files[asset])


def public_klines(
    symbol: str, limit: int = 499, *, timeframe: str = "4h", closed_only: bool = False
) -> list:
    # Do not load a bot config, private exchange client, keys or balances.
    return live_klines.latest(symbol, limit, timeframe, closed_only=closed_only)


def validated_market_bars(
    symbol: str, rows: list, now: pd.Timestamp, timeframe: str
) -> pd.DataFrame:
    # The next open proves the prior bar is complete even near a clock boundary.
    interval = pd.Timedelta(seconds=SECONDS[timeframe])
    if len(rows) < WARMUP + 2:
        raise HTTPException(422, "当前周期的 K 线历史不足。暂时无法判断。")
    try:
        values = market_values(rows, SECONDS[timeframe] * 1000)
    except InvalidCandleSequence as error:
        raise HTTPException(503, "K 线不连续或价格异常。已暂停提醒。") from error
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


@lru_cache(maxsize=32)
def _closed_tile(closed_rows, through, timeframe, structure):
    # A tile depends only on the closed history. Use actual values, not just timestamps:
    # if a source corrects any candle the result is recomputed, even within one interval.
    closed = pd.DataFrame(closed_rows, columns=["date", "open", "high", "low", "close", "volume"])
    interval = pd.Timedelta(seconds=SECONDS[timeframe])
    signals, _ = price_action_snapshot(closed, as_of=through, interval=interval)
    result = {
        "top_shorts": top_short_events(
            closed, signals, as_of=through, interval=interval, latest_only=True
        )
    }
    if structure:
        result.update(chan_snapshot(closed, timeframe, through, summary_only=True))
    return result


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
    strategy: str | None = None,
    cost_tier: CostTier = "mixed",
    extended: bool = False,
) -> dict:
    history = validated_market_bars(symbol, rows, now, timeframe)
    bars = history.tail(499) if extended else history
    if isinstance(rows, PublicWindow):
        # Validate freshness against the actual clock first; a cache hit is not a new observation.
        now = min(now, pd.Timestamp(rows.fetched_at, unit="s", tz="UTC"))
    interval = pd.Timedelta(seconds=SECONDS[timeframe])
    current = bars.date.iloc[-1]
    base = {
        "symbol": symbol,
        "timeframe": timeframe,
        "seconds": SECONDS[timeframe],
        "as_of": int(now.timestamp()),
        "closed_through": int(current.timestamp()),
    }
    # The other four summary tiles need no sub-bars, oscillators or raw history.
    if short_only:
        closed_rows = tuple(bars.iloc[:-1].itertuples(index=False, name=None))
        return {
            **base,
            **deepcopy(_closed_tile(closed_rows, current, timeframe, structure)),
        }
    signals, pending = price_action_snapshot(bars, as_of=now, interval=interval)
    shorts = top_short_events(bars, signals, as_of=now, interval=interval)
    base["top_shorts"] = shorts

    def informative(tf):
        if tf == timeframe:
            return bars
        extra = public_klines(symbol, timeframe=tf, closed_only=True)
        return validated_market_bars(symbol, extra, now, tf)

    # Existing 5m review URLs without an explicit strategy continue to work.
    selected = strategy or ("swing_5m" if quant and timeframe == "5m" else "chan")
    if quant and strategy is None and timeframe != "5m":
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
    result = {
        **(
            structure_snapshot(symbol, timeframe, bars, now, breaches=breaches)
            if structure or timeframe != "4h"
            else chan_snapshot(bars, timeframe, now)
            if selected == "chan"
            else {}
        ),
        **base,
        "research": research_snapshot(symbol, timeframe, bars, shorts, base["as_of"]),
        "preview": preview,
        "macd_preview": live_macd_preview(bars, timeframe, now),
        "technical_indicators": market_indicator_rows(bars, interval, as_of=now),
        "candles": chart_candles(history),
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
    if selected == "chan":
        result["chan_hierarchy"] = hierarchy_snapshot(
            history, timeframe, now, result["chan_price"], result.get("macd")
        )
    result["strategy"] = REGISTRY.render(
        selected,
        OverlayContext(
            symbol=symbol,
            timeframe=timeframe,
            bars=bars,
            as_of=now,
            snapshot=result,
            signals=signals,
            hourly=lambda: informative("1h"),
            daily=lambda: informative("1d"),
            cost_tier=cost_tier,
            rule_request=lambda: get_config().get("rule_request"),
            legacy_quant=quant and strategy is None,
        ),
    )
    return result


def monitor_snapshot(
    symbol: str,
    rpc: RPC | None,
    timeframe: str = "4h",
    structure: bool = False,
    *,
    breaches: bool = True,
    short_only: bool = False,
    quant: bool = False,
    strategy: str | None = None,
    cost_tier: CostTier = "mixed",
) -> dict:
    """Use the paper bot's actual closed candles. Only fetch the live bar separately."""
    if timeframe != "4h":
        rows = public_klines(symbol, timeframe=timeframe, closed_only=short_only)
        return snapshot(
            symbol,
            rows,
            pd.Timestamp(dt_now()),
            timeframe,
            structure=structure,
            breaches=breaches,
            short_only=short_only,
            quant=quant,
            cost_tier=cost_tier,
            strategy=strategy,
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
            public_klines(symbol, closed_only=short_only),
            pd.Timestamp(dt_now()),
            structure=structure,
            breaches=breaches,
            short_only=short_only,
            quant=quant,
            cost_tier=cost_tier,
            strategy=strategy,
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
    combined = [*rows, live[-1]]
    result = snapshot(
        symbol,
        PublicWindow(combined, live.fetched_at) if isinstance(live, PublicWindow) else combined,
        now,
        structure=structure,
        breaches=breaches,
        short_only=short_only,
        quant=quant,
        cost_tier=cost_tier,
        strategy=strategy,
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
    timeframe: Literal["1d", "4h", "1h", "15m", "5m"] | None = None,
    structure: bool = False,
    rpc: RPC | None = Depends(get_rpc_optional),
    breaches: bool = True,
    short_only: bool = False,
    quant: bool = False,
    strategy: str | None = None,
    cost_tier: CostTier = "mixed",
    extended: bool = False,
):
    response.headers["Cache-Control"] = "no-store"
    try:
        # Matrix requests describe the selected market, not the active chart strategy.
        if short_only:
            timeframe = timeframe or "4h"
        else:
            timeframe = REGISTRY.timeframe(
                strategy or ("swing_5m" if quant and timeframe == "5m" else "chan"), timeframe
            )
    except KeyError as error:
        raise HTTPException(400, "未知看盘策略。") from error
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    try:
        if extended:
            if short_only or quant or strategy not in (None, "chan"):
                raise HTTPException(422, "长历史仅支持缠论结构看盘。")
            rows = public_klines(symbol, limit=EXTENDED_CHAN_LIMIT, timeframe=timeframe)
            return snapshot(
                symbol,
                rows,
                pd.Timestamp(dt_now()),
                timeframe,
                structure=structure,
                breaches=breaches,
                strategy=strategy,
                extended=True,
            )
        return monitor_snapshot(
            symbol,
            rpc,
            timeframe,
            structure,
            breaches=breaches,
            short_only=short_only,
            quant=quant,
            cost_tier=cost_tier,
            strategy=strategy,
        )
    except ccxt.BadSymbol as error:
        raise HTTPException(404, "币安 U 本位合约中未找到这个代码。") from error
    except (ccxt.BaseError, ValueError, TypeError, IndexError) as error:
        logger.warning("%s candles unavailable for %s: %s", timeframe, symbol, error)
        raise HTTPException(502, "未能获取有效的币安行情。稍后自动重试。") from error


@router.get("/swing-alerts/market-context")
def swing_market_context(
    response: Response,
    symbol: Annotated[str, Query(pattern=r"^[A-Z0-9]{1,20}USDT$")] = "ETHUSDT",
    timeframe: str = "15m",
    candles: Annotated[int, Query(ge=5, le=100)] = 5,
    extended: bool = False,
):
    """Market evidence from Binance USD-M only, independent of any configured robot."""
    response.headers["Cache-Control"] = "no-store"
    if timeframe not in SECONDS:
        raise HTTPException(422, f"支持的周期为 {', '.join(SECONDS)}。")
    try:
        # Fetch shorter bars last to reduce the chance of crossing their close time.
        options = {"limit": EXTENDED_CHAN_LIMIT} if extended else {}
        windows = {
            tf: public_klines(symbol, timeframe=tf, closed_only=tf != timeframe, **options)
            for tf in reversed(SECONDS)
        }
        now = pd.Timestamp(dt_now()).floor("s")
        context = {}
        for tf in SECONDS:
            rows = windows[tf]
            bars = validated_market_bars(symbol, rows, now, tf)
            interval = pd.Timedelta(seconds=SECONDS[tf])
            observed = (
                pd.Timestamp(rows.fetched_at, unit="s", tz="UTC")
                if isinstance(rows, PublicWindow)
                else None
            )
            if observed is None or not now.floor(interval) <= observed <= now:
                raise HTTPException(503, f"{tf} 行情观察时间尚未同步。请稍后重试。")
            context[tf] = period_context(
                bars, tf, observed, include_preview=tf == timeframe, candle_count=candles
            )
        return {
            "schema": "swing-alerts/market-context/v1",
            "symbol": symbol,
            "market": "binance_usdm_perpetual",
            "timeframe": timeframe,
            "as_of": int(now.timestamp()),
            "periods": context,
        }
    except ccxt.BadSymbol as error:
        raise HTTPException(404, "币安 U 本位合约中未找到这个代码。") from error
    except (ccxt.BaseError, ValueError, TypeError, IndexError, OverflowError) as error:
        logger.warning("Market context unavailable for %s: %s", symbol, error)
        raise HTTPException(502, "未能获取有效的币安行情。请稍后重试。") from error


@router.get("/swing-alerts/strategies")
def swing_strategies():
    return {"strategies": REGISTRY.catalog()}


@router.get("/swing-alerts/watchlist")
def swing_watchlist(response: Response, symbols: Annotated[str, Query(max_length=2500)] = ""):
    response.headers["Cache-Control"] = "no-store"
    requested = list(
        dict.fromkeys(
            sym
            for token in symbols.split(",")
            if re.fullmatch(r"[A-Z0-9]{1,20}USDT", sym := token.strip().upper())
        )
    )
    if not requested:
        raise HTTPException(400, "请提供有效的 USDT 合约代码列表。")
    try:
        observed, batch = public_tickers.latest()
    except (ccxt.BaseError, ValueError) as error:
        logger.warning("Public USD-M ticker batch unavailable: %s", error)
        raise HTTPException(502, "未能获取币安自选行情。稍后自动重试。") from error
    if not any(symbol in batch for symbol in requested):
        raise HTTPException(400, "币安本次行情中未找到任何指定的 USDT 合约。")
    fields = ("last", "change", "change_pct", "quote_volume")
    return {
        "updated_at": observed,
        "items": [
            {"symbol": symbol, **dict(zip(fields, batch.get(symbol, (None,) * 4), strict=True))}
            for symbol in requested
        ],
    }


def _local_history(request: Request, response: Response):
    # The standalone viewer can be configured with external hosts. Its private
    # research archive is intentionally not exposed there; check peer, not Host.
    try:
        local = request.client is not None and ip_address(request.client.host).is_loopback
    except ValueError:
        local = False
    if not local:
        raise HTTPException(403, "历史研究归档仅允许本机访问。")
    response.headers["Cache-Control"] = "no-store"


def _history_read(fn, *args):
    try:
        return fn(*args)
    except swing_history.HistoryRequestError as error:
        raise HTTPException(404, "不支持该历史归档查询或交易。") from error
    except (OSError, KeyError, ValueError, TypeError, IndexError, OverflowError) as error:
        # Never expose a local path, artifact digest or private raw ledger.
        logger.warning("Local history archive unavailable: %s", type(error).__name__)
        raise HTTPException(503, "历史研究归档缺失或无法完整验证。不显示未验证结果。") from error


@router.get("/swing-alerts/history/catalog")
def history_catalog(request: Request, response: Response):
    _local_history(request, response)
    return _history_read(swing_history.catalog)


@router.get("/swing-alerts/history")
def history_page(
    request: Request,
    response: Response,
    symbol: Annotated[str, Query(pattern=r"^(ALL|[A-Z0-9]{1,20}USDT)$")] = "ETHUSDT",
    sizing: Literal["fixed", "fractional"] = "fixed",
    cost_tier: CostTier = "mixed",
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 50,
):
    _local_history(request, response)
    return _history_read(swing_history.history, symbol, sizing, cost_tier, page, page_size)


@router.get("/swing-alerts/history/candles")
def history_candles(
    request: Request,
    response: Response,
    symbol: Annotated[str, Query(pattern=r"^[A-Z0-9]{1,20}USDT$")] = "ETHUSDT",
    sizing: Literal["fixed", "fractional"] = "fixed",
    cost_tier: CostTier = "mixed",
    start: int | None = None,
    limit: Annotated[int, Query(ge=96, le=1000)] = 512,
    trade_id: Annotated[str | None, Query(max_length=80)] = None,
):
    _local_history(request, response)
    return _history_read(swing_history.candles, symbol, sizing, cost_tier, start, limit, trade_id)
