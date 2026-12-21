"""Compare both 4h paper strategies on local Binance futures candles, without credentials."""

import argparse

import pandas as pd
from pandas import DataFrame

from freqtrade.configuration.config_validation import validate_config_consistency
from freqtrade.data.btanalysis.historic_precision import get_tick_size_over_time
from freqtrade.enums import MarginMode, RunMode, TradingMode
from freqtrade.exchange.binance import Binance
from freqtrade.optimize.backtesting import Backtesting
from freqtrade.strategy.price_action import BAR
from scripts.check_swing_alerts import ROOT, SAMPLES, load_bars


STRATEGIES = ("Swing4hPaper", "Swing4hTopShortPaper")
PAIRS = ("BTC/USDT:USDT", "ETH/USDT:USDT")
FEE = 0.0005
SLIPPAGE = 0.0002
OUTPUT = ROOT / "swing4h_top_short"


def offline_market(pair: str) -> dict:
    """Fixed assumptions for these two linear contracts. No exchange metadata request."""
    coin = pair.split("/")[0]
    return {
        "id": coin + "USDT",
        "base": coin,
        "quote": "USDT",
        "symbol": pair,
        "type": "swap",
        "swap": True,
        "future": False,
        "spot": False,
        "active": True,
        "linear": True,
        "inverse": False,
        "contract": True,
        "contractSize": 1.0,
        "settle": "USDT",
        "baseId": coin,
        "quoteId": "USDT",
        "settleId": "USDT",
        "taker": FEE,
        "maker": 0.0002,
        "precision": {"price": 0.1 if coin == "BTC" else 0.01, "amount": 0.001},
        "limits": {
            "amount": {"min": 0.001, "max": None},
            "cost": {"min": 100 if coin == "BTC" else 20, "max": None},
        },
        "info": {},
    }


def paper_config(folder: str) -> dict:
    # Construct a fresh config. Never load a running bot's account, database or API settings.
    return {
        "strategy_list": list(STRATEGIES),
        "timeframe": "4h",
        "timeframe_detail": "5m",
        "user_data_dir": ROOT.parent,
        "datadir": ROOT / folder,
        "dataformat_ohlcv": "feather",
        "runmode": RunMode.BACKTEST,
        "dry_run": True,
        "dry_run_wallet": 1000,
        "tradable_balance_ratio": 0.99,
        "stake_amount": 150,
        "stake_currency": "USDT",
        "max_open_trades": 2,
        "exchange": {"name": "binance", "pair_whitelist": list(PAIRS), "pair_blacklist": []},
        "pairlists": [{"method": "StaticPairList"}],
        "trading_mode": TradingMode.FUTURES,
        "margin_mode": MarginMode.ISOLATED,
        "entry_pricing": {"price_side": "other", "use_order_book": True, "order_book_top": 1},
        "exit_pricing": {"price_side": "other", "use_order_book": True, "order_book_top": 1},
        "order_types": {
            "entry": "market",
            "exit": "market",
            "stoploss": "market",
            "stoploss_on_exchange": False,
        },
        "fee": FEE,
        "export": "none",
        "timerange": "",
    }


def run_period(folder: str, *, research_path: str | None = None) -> DataFrame:
    config = paper_config(folder)
    if research_path:
        config["strategy_path"] = research_path
        config["strategy_list"].append("Swing4hTrendStudy")
    validate_config_consistency(config, preliminary=True)
    exchange = Binance(config, validate=False, load_leverage_tiers=True)
    try:
        exchange._markets = exchange._api.set_markets([offline_market(pair) for pair in PAIRS])
        exchange.validate_config(config)
        bt = Backtesting(config, exchange=exchange)
        bt._load_bt_data_detail()
        bars = {}
        for pair in PAIRS:
            data = load_bars(pair.split("/")[0], [folder])
            detail = bt.detail_data[pair].set_index("date")
            start, end = data.date.iloc[0], data.date.iloc[-1] + BAR
            if not detail.index.equals(pd.date_range(start, end, freq="5min", inclusive="left")):
                raise ValueError(f"{pair}: incomplete 5m path")
            funding = bt.futures_data[pair]
            expected = pd.date_range(start, end, freq="8h", inclusive="left")
            if not pd.DatetimeIndex(funding.date).equals(expected) or funding.isna().any().any():
                raise ValueError(f"{pair}: incomplete funding or mark data")
            data["volume"] = detail.volume.resample(BAR).sum().to_numpy()
            bt.price_pair_prec[pair] = get_tick_size_over_time(data.copy())
            bt.available_pairs.append(pair)
            bars[pair] = data
        # Use the same warm-up for both versions and all three independent runs.
        bt.required_startup = max(30, bt.required_startup)
        results = []
        for strategy in bt.strategylist:
            name = strategy.get_strategy_name()
            dates = bt.backtest_one_strategy(strategy, bars, bt.timerange)
            trades = bt.all_bt_content[name]["results"]
            verify_costs(trades)
            print(name, *dates, len(trades), "trades", flush=True)
            results.append(trades.assign(strategy=name, period=folder))
        return pd.concat(results, ignore_index=True)
    finally:
        Backtesting.cleanup()
        exchange.close()


def verify_costs(trades: DataFrame) -> None:
    """Reconcile each 1x linear contract against fills, both fees and signed funding."""
    if not (trades.leverage.eq(1) & trades.fee_open.eq(FEE) & trades.fee_close.eq(FEE)).all():
        raise ValueError("Unexpected leverage or fee rate")
    change = trades.close_rate - trades.open_rate
    gross = trades.amount * change.where(~trades.is_short, -change)
    fees = FEE * trades.amount * (trades.open_rate + trades.close_rate)
    delta = gross - fees + trades.funding_fees - trades.profit_abs
    if not delta.abs().lt(1e-7).all():
        raise ValueError("Trade P&L does not reconcile with fees and funding")


def overlapping_shorts(trades: DataFrame) -> DataFrame:
    """One row per pair of overlapping shorts. Do not sum across overlapping pairs."""
    shorts = trades.loc[trades.is_short]
    columns = ["period", "strategy", "open_date", "close_date", "profit_abs"]
    btc, eth = [shorts.loc[shorts.pair == pair, columns] for pair in PAIRS]
    matches = btc.merge(eth, on=["period", "strategy"], suffixes=("_btc", "_eth"))
    both = matches.loc[
        (matches.open_date_btc < matches.close_date_eth)
        & (matches.open_date_eth < matches.close_date_btc)
    ].copy()
    both["joint_net"] = both.profit_abs_btc + both.profit_abs_eth
    both["both_lost"] = (both.profit_abs_btc < 0) & (both.profit_abs_eth < 0)
    return both


def metrics(trades: DataFrame) -> dict:
    net = trades.profit_abs
    wins, losses = net[net > 0], net[net < 0]
    # Group simultaneous closes first and include the starting balance in the peak.
    closes = trades.groupby("close_date").profit_abs.sum()
    equity = closes.cumsum()
    drawdown = equity.cummax().clip(lower=0) - equity
    losing = closes.lt(0).groupby(closes.ge(0).cumsum()).sum()
    turnover = trades.amount * (trades.open_rate + trades.close_rate)
    return {
        "n": len(trades),
        "win_pct": 100 * len(wins) / len(trades) if len(trades) else None,
        "net": net.sum(),
        "mean_net": net.mean(),
        "avg_win_loss": wins.mean() / -losses.mean() if len(wins) and len(losses) else None,
        "stops": trades.exit_reason.eq("stop_loss").sum(),
        "losing_closes": losing.max() if len(losing) else 0,
        "closed_drawdown": drawdown.max() if len(equity) else 0,
        "funding": trades.funding_fees.sum(),
        "slipped_net": net.sum() - SLIPPAGE * turnover.sum(),
    }


def summarize(trades: DataFrame) -> DataFrame:
    rows = []
    for period, group in [*trades.groupby("period", sort=False), ("combined", trades)]:
        for name, version in group.groupby("strategy", sort=False):
            for group_name, selected in [("both", version), *version.groupby("pair")]:
                for side, part in (("short", selected[selected.is_short]), ("all", selected)):
                    rows.append(
                        {"period": period, "strategy": name, "pair": group_name, "side": side}
                        | metrics(part)
                    )
    return DataFrame(rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--save", action="store_true", help=f"Write summary and trades to {OUTPUT}")
    args = parser.parse_args()
    trades = pd.concat(
        [run_period(folder) for folders in SAMPLES.values() for folder in folders],
        ignore_index=True,
    )
    summary = summarize(trades)
    overlaps = overlapping_shorts(trades)
    print(summary.round(3).to_string(index=False))
    print(
        overlaps.groupby("strategy").agg(
            overlaps=("joint_net", "size"),
            both_lost=("both_lost", "sum"),
            worst=("joint_net", "min"),
        )
    )
    if args.save:
        OUTPUT.mkdir(exist_ok=True)
        columns = [
            "period",
            "strategy",
            "pair",
            "is_short",
            "open_date",
            "close_date",
            "enter_tag",
            "exit_reason",
            "amount",
            "open_rate",
            "close_rate",
            "leverage",
            "fee_open",
            "fee_close",
            "funding_fees",
            "profit_abs",
        ]
        trades[columns].to_csv(OUTPUT / "trades.csv", index=False)
        summary.to_csv(OUTPUT / "summary.csv", index=False)
        overlaps.to_csv(OUTPUT / "overlapping_shorts.csv", index=False)


if __name__ == "__main__":
    main()
