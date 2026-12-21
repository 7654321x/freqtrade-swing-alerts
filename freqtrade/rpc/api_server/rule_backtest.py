"""Run rule-based backtests in an isolated Freqtrade process."""

import asyncio
import json
import struct
import sys
from copy import deepcopy
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, model_validator

from freqtrade.rpc.api_server.deps import get_config


router = APIRouter()
BEIJING = timezone(timedelta(hours=8))
_worker: asyncio.subprocess.Process | None = None
_worker_lock = asyncio.Lock()

RULES = {
    "ema": {"label": "EMA", "params": [["快线", 9, 2, 180], ["慢线", 21, 3, 200]]},
    "sma": {"label": "MA", "params": [["快线", 5, 2, 180], ["慢线", 20, 3, 200]]},
    "macd": {
        "label": "MACD",
        "params": [["快线", 9, 2, 180], ["慢线", 21, 3, 200], ["信号", 7, 2, 50]],
    },
    "sar": {"label": "SAR", "params": [["步长", 0.02, 0.001, 1], ["上限", 0.2, 0.001, 1]]},
    "rsi": {"label": "RSI", "params": [["周期", 14, 2, 200], ["阈值", 50, 0, 100]]},
    "kdj": {
        "label": "KDJ (K / D)",
        "params": [["周期", 9, 2, 200], ["K 平滑", 3, 1, 50], ["D 平滑", 3, 1, 50]],
    },
    "boll": {
        "label": "布林带 (价格 / 中轨)",
        "params": [["周期", 20, 2, 200], ["倍数", 2, 0.1, 10]],
    },
}


class Condition(BaseModel):
    indicator: Literal["ema", "sma", "macd", "sar", "rsi", "kdj", "boll"]
    event: Literal[
        "cross_up",
        "cross_down",
        "above",
        "below",
        "above_upper",
        "below_lower",
        "cross_upper",
        "cross_lower",
    ]
    params: list[float] = Field(max_length=3)

    @model_validator(mode="after")
    def check_parameters(self):
        bounds = RULES[self.indicator]["params"]
        if len(bounds) != len(self.params) or any(
            not low <= value <= high
            for value, (_, _, low, high) in zip(self.params, bounds, strict=True)
        ):
            raise ValueError("指标参数超出允许范围")
        if self.event.endswith(("upper", "lower")) and self.indicator != "boll":
            raise ValueError("上轨和下轨仅适用于布林带")
        integers = {"ema": 2, "sma": 2, "macd": 3, "sar": 0, "rsi": 1, "kdj": 3, "boll": 1}
        if any(not value.is_integer() for value in self.params[: integers[self.indicator]]):
            raise ValueError("周期必须是整数")
        if self.indicator in ("ema", "sma", "macd") and self.params[0] >= self.params[1]:
            raise ValueError("快线周期应小于慢线")
        if self.indicator == "sar" and self.params[0] > self.params[1]:
            raise ValueError("SAR 步长应小于或等于上限")
        return self


class RuleRequest(BaseModel):
    pair: str = Field(max_length=80)
    timeframe: str = Field(max_length=6)
    start: date
    end: date
    strategy: Literal["rules", "v11"] = "rules"
    side: Literal["long", "short", "both"] = "long"
    entry: list[Condition] = Field(default_factory=list, max_length=8)
    exit: list[Condition] = Field(default_factory=list, max_length=8)
    entry_mode: Literal["all", "any"] = "all"
    exit_mode: Literal["all", "any"] = "any"
    fee_pct: float = Field(default=0.04, ge=0, le=5)
    wallet: float = Field(default=1000, gt=0, le=1e9)
    stake: float = Field(default=100, gt=0, le=1e9)
    stop_pct: float = Field(default=1, gt=0, le=100)
    target_pct: float = Field(default=2, ge=0, le=100)

    @model_validator(mode="after")
    def check_settings(self):
        if self.start > self.end or self.stake > self.wallet:
            raise ValueError("请检查日期顺序和每笔仓位")
        if self.strategy == "rules" and (not self.entry or not self.exit):
            raise ValueError("至少填写一条入场条件和一条离场条件")
        if ":" not in self.pair and (self.side != "long" or self.strategy == "v11"):
            raise ValueError("此现货数据仅支持做多。策略1需要合约数据")
        return self


def datasets(config):
    from freqtrade.data.history import get_datahandler
    from freqtrade.enums import CandleType, TradingMode

    handler = get_datahandler(Path(config["datadir"]), config.get("dataformat_ohlcv", "feather"))
    rows = []
    for mode in (TradingMode.SPOT, TradingMode.FUTURES):
        kind = CandleType.from_string(mode.value)
        for pair, tf, candle_type in sorted(
            handler.ohlcv_get_available_data(handler._datadir, mode)
        ):
            if candle_type != kind:
                continue
            first, last, count = handler.ohlcv_data_min_max(pair, tf, candle_type)
            if count:
                rows.append(
                    dict(
                        pair=pair,
                        timeframe=tf,
                        start=first.astimezone(BEIJING).date(),
                        end=last.astimezone(BEIJING).date(),
                        candles=count,
                    )
                )
    return rows


@router.get("/rule-backtest/datasets")
def available_datasets(config=Depends(get_config)):
    return {"datasets": datasets(config), "rules": RULES}


@router.post("/rule-backtest")
async def run_rule_backtest(request: RuleRequest, config=Depends(get_config)):
    from freqtrade.data.history import get_datahandler
    from freqtrade.enums import CandleType

    futures = ":" in request.pair
    mode = "futures" if futures else "spot"
    datadir = Path(config["datadir"])
    data_format = config.get("dataformat_ohlcv", "feather")
    handler = get_datahandler(datadir, data_format)
    candle_type = CandleType.from_string(mode)
    from freqtrade.enums import TradingMode

    known = handler.ohlcv_get_available_data(datadir, TradingMode(mode))
    if (request.pair, request.timeframe, candle_type) not in known:
        raise HTTPException(422, "该交易对及周期缺少本地行情。请先下载数据")
    first, last, count = handler.ohlcv_data_min_max(request.pair, request.timeframe, candle_type)
    if (
        not count
        or request.start < first.astimezone(BEIJING).date()
        or request.end > last.astimezone(BEIJING).date()
    ):
        raise HTTPException(422, "请选择本地行情覆盖的日期")

    userdir = Path(config["user_data_dir"])
    start = datetime.combine(request.start, time.min, BEIJING)
    stop = datetime.combine(request.end + timedelta(days=1), time.min, BEIJING)
    exchange_settings = deepcopy(config["exchange"])
    from freqtrade.configuration import remove_exchange_credentials

    remove_exchange_credentials(exchange_settings, True)
    exchange_settings.update(pair_whitelist=[request.pair], pair_blacklist=[])
    worker_config = {
        "exchange": exchange_settings,
        "pairlists": [{"method": "StaticPairList"}],
        "stake_currency": request.pair.split("/")[1].split(":")[0],
        "stake_amount": request.stake,
        "dry_run_wallet": request.wallet,
        "dry_run": True,
        "tradable_balance_ratio": 0.999,
        "max_open_trades": 1,
        "trading_mode": mode,
        "margin_mode": "isolated" if futures else "",
        "timeframe": request.timeframe,
        "timerange": f"{int(start.timestamp())}-{int(stop.timestamp()) - 1}",
        "datadir": str(datadir),
        "user_data_dir": str(userdir),
        "dataformat_ohlcv": data_format,
        "strategy": "策略1" if request.strategy == "v11" else "RuleBacktestStrategy",
        "rule_request": request.model_dump(mode="json"),
        "fee": request.fee_pct / 100,
        "entry_pricing": {"price_side": "other", "use_order_book": futures},
        "exit_pricing": {"price_side": "other", "use_order_book": futures},
        "order_types": {
            "entry": "market",
            "exit": "market",
            "stoploss": "market",
            "stoploss_on_exchange": False,
        },
    }
    response = await _ask_worker(worker_config)
    if "error" in response:
        raise HTTPException(422, response["error"])
    return response


async def _stop_worker():
    global _worker
    if _worker is not None:
        if _worker.returncode is None:
            _worker.stdin.close()
            try:
                await asyncio.wait_for(_worker.wait(), timeout=3)
            except TimeoutError:
                _worker.kill()
                await _worker.wait()
        _worker = None


router.add_event_handler("shutdown", _stop_worker)


async def _ask_worker(config):
    global _worker
    async with _worker_lock:
        if _worker is None or _worker.returncode is not None:
            _worker = await asyncio.create_subprocess_exec(
                sys.executable,
                "-m",
                "freqtrade.rpc.api_server.rule_backtest",
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
            )
        try:
            async with asyncio.timeout(180):
                _worker.stdin.write(json.dumps(config).encode("utf-8") + b"\n")
                await _worker.stdin.drain()
                (size,) = struct.unpack("!I", await _worker.stdout.readexactly(4))
                return json.loads(await _worker.stdout.readexactly(size))
        except TimeoutError as error:
            await _stop_worker()
            raise HTTPException(504, "回测超过三分钟。请缩短区间后重试") from error
        except (asyncio.IncompleteReadError, BrokenPipeError) as error:
            await _stop_worker()
            raise HTTPException(502, "回测进程中断。请重试") from error
        except asyncio.CancelledError:
            await _stop_worker()
            raise


def run_worker(config, exchanges):
    from freqtrade.enums import CandleType, MarginMode, PriceType, RunMode, TradingMode
    from freqtrade.exchange import timeframe_to_seconds
    from freqtrade.optimize.backtesting import Backtesting
    from freqtrade.optimize.optimize_reports import generate_backtest_stats
    from freqtrade.resolvers import ExchangeResolver

    config.update(
        datadir=Path(config["datadir"]),
        user_data_dir=Path(config["user_data_dir"]),
        trading_mode=TradingMode(config["trading_mode"]),
        margin_mode=MarginMode(config["margin_mode"]),
        runmode=RunMode.BACKTEST,
        candle_type_def=CandleType.from_string(config["trading_mode"]),
        liquidation_buffer=0.05,
        stoploss_price_type=PriceType.LAST,
    )
    key = (config["exchange"]["name"], config["trading_mode"], config["margin_mode"])
    if key not in exchanges:
        exchanges[key] = ExchangeResolver.load_exchange(config, load_leverage_tiers=True)
    engine = Backtesting(config, exchange=exchanges[key], progress_callback=lambda _: None)
    try:
        data, timerange = engine.load_bt_data()
        strategy = engine.strategylist[0]
        start, last = engine.backtest_one_strategy(strategy, data, timerange)
        result = generate_backtest_stats(data, engine.all_bt_content, min_date=start, max_date=last)
        stats = result["strategy"][strategy.get_strategy_name()]
        trades = []
        for trade in stats["trades"]:
            amount = trade["amount"]
            fees = amount * (
                trade["open_rate"] * trade["fee_open"] + trade["close_rate"] * trade["fee_close"]
            )
            funding = trade.get("funding_fees") or 0
            trades.append(
                dict(
                    open_time=trade["open_timestamp"] // 1000,
                    close_time=trade["close_timestamp"] // 1000,
                    open_rate=trade["open_rate"],
                    close_rate=trade["close_rate"],
                    is_short=trade["is_short"],
                    net=trade["profit_abs"],
                    fees=fees,
                    funding=funding,
                    gross=trade["profit_abs"] + fees - funding,
                    minutes=trade["trade_duration"],
                    reason=trade["exit_reason"],
                    tag=trade.get("enter_tag"),
                    quantity=amount,
                    stake=trade["stake_amount"],
                    return_ratio=trade["profit_ratio"],
                )
            )
        frame = next(iter(data.values()))
        frame = frame.loc[
            frame.date.between(start, last), ["date", "open", "high", "low", "close", "volume"]
        ].copy()
        frame["date"] = frame.date.map(lambda value: int(value.timestamp()))
        summary = {
            key: stats.get(key)
            for key in (
                "total_trades",
                "wins",
                "losses",
                "draws",
                "winrate",
                "profit_total",
                "profit_total_abs",
                "max_drawdown_account",
                "max_drawdown_abs",
                "max_relative_drawdown",
                "starting_balance",
                "expectancy",
                "holding_avg_s",
                "winner_holding_avg_s",
                "loser_holding_avg_s",
                "profit_factor",
            )
        }
        summary.update(
            fees=sum(t["fees"] for t in trades),
            funding=sum(t["funding"] for t in trades),
            gross=sum(t["gross"] for t in trades),
        )
        return dict(
            summary=summary,
            trades=trades,
            candles=json.loads(frame.to_json(orient="values")),
            candle_seconds=timeframe_to_seconds(config["timeframe"]),
            currency=config["stake_currency"],
        )
    finally:
        engine.cleanup()


if __name__ == "__main__":
    import contextlib

    exchanges = {}
    for line in sys.stdin.buffer:
        try:
            with contextlib.redirect_stdout(sys.stderr):
                result = run_worker(json.loads(line), exchanges)
            payload = json.dumps(result, allow_nan=False).encode("utf-8")
        except Exception as error:
            payload = json.dumps({"error": str(error)}).encode("utf-8")
        sys.stdout.buffer.write(struct.pack("!I", len(payload)) + payload)
        sys.stdout.buffer.flush()
