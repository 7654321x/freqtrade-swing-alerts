"""Five-minute Binance USD-M paper strategy. Never enable live trading."""

import logging
from copy import copy
from datetime import UTC, datetime
from math import isclose, isfinite

import pandas as pd
from pandas import DataFrame
from sqlalchemy import and_, bindparam, func, or_, select

from freqtrade.enums import RunMode
from freqtrade.exceptions import OperationalException
from freqtrade.persistence import LocalTrade, Trade
from freqtrade.strategy import IStrategy, stoploss_from_absolute
from freqtrade.strategy.swing_5m import (
    HORIZON,
    MAX_RISK,
    STEP,
    RiskBook,
    Rules,
    entries,
    exits,
    indicators,
    levels,
)
from freqtrade.util import dt_now


logger = logging.getLogger(__name__)
_CLOSED = (
    Trade.is_open.is_(False),
    or_(Trade.close_date <= bindparam("cutoff"), Trade.close_date.is_(None)),
)
_SAME_SIDE = (
    select(func.count(Trade.id))
    .where(Trade.is_open.is_(True), Trade.is_short == bindparam("short"))
    .correlate(None)
    .scalar_subquery()
)
_RISK_TOTALS = select(
    func.count(Trade.id),
    func.coalesce(func.sum(Trade.id), 0),
    func.max(Trade.id),
    func.coalesce(func.sum(Trade.close_profit_abs), 0),
    _SAME_SIDE,
).where(*_CLOSED)


class Swing5mPaper(IStrategy):
    INTERFACE_VERSION = 3
    timeframe = "5m"
    informative_timeframe = "1h"
    can_short = True
    process_only_new_candles = True
    startup_candle_count = 240
    ignore_buying_expired_candle_after = 300
    use_custom_stoploss = True
    use_exit_signal = True
    use_custom_roi = True
    minimal_roi = {}
    stoploss = -MAX_RISK
    position_adjustment_enable = False
    order_types = {
        "entry": "limit",
        "exit": "market",
        "stoploss": "market",
        "stoploss_on_exchange": False,
    }
    unfilledtimeout = {"entry": 5, "exit": 5, "unit": "minutes"}
    rules = Rules()

    def bot_start(self, **kwargs) -> None:
        if (
            self.config.get("dry_run") is not True
            or self.config.get("runmode") == RunMode.LIVE
            or getattr(getattr(self, "dp", None), "runmode", None) == RunMode.LIVE
        ):
            raise OperationalException("Swing5mPaper refuses live trading. Use --dry-run.")
        if self.timeframe != "5m" or self.config.get("timeframe", "5m") != "5m":
            raise OperationalException("Swing5mPaper requires 5m candles.")
        orders = self.config.get("order_types", self.order_types)
        timeout = self.config.get("unfilledtimeout", self.unfilledtimeout)
        if (
            orders.get("entry") != "limit"
            or orders.get("stoploss") != "market"
            or timeout.get("entry") != 5
            or timeout.get("unit", "minutes") != "minutes"
        ):
            raise OperationalException("Require a 5-minute entry limit and a market stop.")
        if (
            not self.use_custom_stoploss
            or self.stoploss != -MAX_RISK
            or self.position_adjustment_enable
        ):
            raise OperationalException("Keep the 2% emergency stop, ATR exits and single entries.")
        try:
            self.rules = Rules(
                self.config.get("swing_min_expected_move_pct", 0.006),
                self.config.get("swing_cooldown_bars", 12),
                self.config.get("swing_max_same_side_trades", 2),
                self.config.get("swing_daily_loss_limit_pct", 0.03),
            )
            funds = self.config.get("dry_run_wallet", 1000)
            if isinstance(funds, dict):
                funds = funds.get("USDT")
            if type(funds) not in (float, int) or not isfinite(funds) or funds <= 0:
                raise ValueError("Missing positive dry-run USDT balance")
            self.initial_equity = float(funds)
            self._risk_source = None
        except ValueError as exc:
            raise OperationalException(str(exc)) from exc

    def informative_pairs(self):
        return [(pair, self.informative_timeframe) for pair in self.dp.current_whitelist()]

    def populate_indicators(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        hourly = self.dp.get_pair_dataframe(
            pair=metadata["pair"], timeframe=self.informative_timeframe
        )
        as_of = (
            dt_now()
            if self.config.get("runmode") in (RunMode.DRY_RUN, RunMode.LIVE)
            else dataframe.date.iloc[-1]
        )
        return indicators(dataframe, hourly, as_of)

    def populate_entry_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        return entries(dataframe, self.rules)

    def populate_exit_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        return exits(dataframe)

    def _signal(self, pair, at):
        frame, _ = self.dp.get_analyzed_dataframe(pair, self.timeframe)
        last = pd.Timestamp(at).tz_convert("UTC").floor(STEP) - STEP
        rows = frame.loc[frame.date == last]
        if len(rows) != 1:
            raise ValueError("No closed 5m signal")
        return rows.iloc[0]

    def custom_entry_price(
        self, pair, trade, current_time, proposed_rate, entry_tag, side, **kwargs
    ):
        # Never chase a gap away from the signal. Same-side quotes can improve the limit.
        close = float(self._signal(pair, current_time).close)
        return min(close, proposed_rate) if side == "long" else max(close, proposed_rate)

    def _reset_risk(self, source):
        self._risk_source = source
        self._risk_book = RiskBook(self.initial_equity, self.rules)
        self._risk_count = 0
        self._risk_last = None
        self._risk_totals = (0, 0, None, 0)

    def _db_closures(self, cutoff, totals):
        if totals == self._risk_totals:
            return ()
        count, id_sum, _, profit = totals
        _, old_ids, _, old_profit = self._risk_totals
        criteria = list(_CLOSED)
        if self._risk_last is not None:
            date, last_closed_trade_id = self._risk_last
            date = date.replace(tzinfo=None)
            criteria.append(
                or_(
                    Trade.close_date > date,
                    and_(Trade.close_date == date, Trade.id > last_closed_trade_id),
                )
            )

        def load(filters):
            query = Trade.get_trades_query(filters, include_orders=False)
            return Trade.session.scalars(query, {"cutoff": cutoff}).all()

        rows = load(criteria)
        # A backdated close or a delete-and-replace RPC can leave the count unchanged.
        if (
            count <= self._risk_count
            or len(rows) != count - self._risk_count
            or sum(t.id for t in rows) != id_sum - old_ids
            or not isclose(old_profit + sum(t.close_profit_abs for t in rows), profit, abs_tol=1e-9)
        ):
            self._reset_risk(self._risk_source)
            rows = load(list(_CLOSED))
            if len(rows) != count:
                raise ValueError("Closed history changed during risk replay")
        self._risk_totals = totals
        return rows

    def _entry_risk(self, at, short):
        """Replay once on startup; settle only new closes in chronological order thereafter."""
        source = Trade.session.get_bind() if Trade.use_db else LocalTrade.bt_trades
        if source is not self._risk_source or at < self._risk_at:
            self._reset_risk(source)
        self._risk_at = at
        if Trade.use_db:
            cutoff = at.astimezone(UTC).replace(tzinfo=None)
            # One read for both limits; load neither open orders nor old trades.
            stats = Trade.session.execute(_RISK_TOTALS, {"cutoff": cutoff, "short": short}).one()
            totals, same_side = stats[:-1], stats[-1]
            count = totals[0]
            rows = self._db_closures(cutoff, totals)
        else:
            same_side = sum(t.is_short == short for t in Trade.get_trades_proxy(is_open=True))
            count = len(source)  # Freqtrade appends on close and replaces the list on reset.
            if count < self._risk_count:
                self._reset_risk(source)
            rows = source[self._risk_count :]
            if self._risk_last is not None and any(
                self._close_order(row) < self._risk_last for row in rows
            ):
                self._reset_risk(source)
                rows = source
        for row in sorted(rows, key=self._close_order):
            date, trade_id = self._close_order(row)
            if date > at:
                break
            self._risk_book.settle(
                int(date.timestamp()), row.pair, row.close_profit_abs, row.exit_reason
            )
            self._risk_last = (date, trade_id)
            self._risk_count += 1
        if not Trade.use_db and self._risk_count != count:
            # A preloaded simulation can include future closes out of append order.
            # Reconstruct next time; never skip an unconsumed close or use it in advance.
            self._risk_source = None
        return self._risk_book, same_side

    @staticmethod
    def _close_order(row):
        return row.close_date_utc, row.id

    def confirm_trade_entry(
        self,
        pair: str,
        order_type: str,
        amount: float,
        rate: float,
        time_in_force: str,
        current_time: datetime,
        entry_tag: str | None,
        side: str,
        **kwargs,
    ) -> bool:
        try:
            if (
                side not in {"long", "short"}
                or order_type != "limit"
                or not isfinite(rate)
                or rate <= 0
            ):
                return False
            short = side == "short"
            now = int(current_time.timestamp())
            book, same = self._entry_risk(current_time, short)
            # block advances the UTC day; do not advance the settlement cursor's ledger.
            reason = copy(book).block(now, pair, same)
            if reason:
                logger.info("5m entry skipped %s (%s)", pair, reason)
                return False
            signal = self._signal(pair, current_time)
            target = signal.support_1h if short else signal.resistance_1h
            space = (rate - target) / rate if short else (target - rate) / rate
            return bool(signal[f"enter_{side}"] == 1 and space >= self.rules.min_space)
        except Exception as exc:
            self._risk_source = None  # Reconstruct after a failed or partial replay.
            logger.warning("5m entry skipped %s (%s)", pair, type(exc).__name__)
            return False

    def _levels(self, pair, trade):
        atr = trade.get_custom_data("swing5m_atr")
        if atr is None:
            atr = float(self._signal(pair, trade.open_date_utc).entry_atr)
            if not isfinite(atr) or atr <= 0:
                raise ValueError("Missing entry ATR")
            trade.set_custom_data("swing5m_atr", atr)
        return levels(trade.open_rate, atr, trade.is_short, trade.fee_open, trade.fee_close)

    def custom_stoploss(
        self, pair, trade, current_time, current_rate, current_profit, after_fill=False, **kwargs
    ):
        try:
            initial, trigger, neutral, _ = self._levels(pair, trade)
            armed = trade.get_custom_data("swing5m_armed") is True
            if not armed and (
                current_rate <= trigger if trade.is_short else current_rate >= trigger
            ):
                trade.set_custom_data("swing5m_armed", True)
                armed = True
            return (
                stoploss_from_absolute(
                    neutral if armed else initial, current_rate, trade.is_short, trade.leverage
                )
                or None
            )
        except Exception as exc:
            logger.warning("Keeping 5m protective stop %s (%s)", pair, type(exc).__name__)
            return None

    def custom_roi(self, pair, trade, current_time, trade_duration, entry_tag, side, **kwargs):
        # Translate the fixed target price to Freqtrade's fee-adjusted ROI.
        try:
            target = self._levels(pair, trade)[-1]
            return trade.calc_profit_ratio(target)
        except Exception as exc:
            logger.warning("Skipping 5m custom ROI %s (%s)", pair, type(exc).__name__)
            return None

    def custom_exit(self, pair, trade, current_time, current_rate, current_profit, **kwargs):
        if current_time - trade.open_date_utc >= HORIZON * STEP:
            return "time_4h"
        return None


class Swing5mMultiTF(Swing5mPaper):
    """The same dry-run strategy under its multi-timeframe research name."""
