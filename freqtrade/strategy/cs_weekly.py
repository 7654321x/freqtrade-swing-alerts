"""Preregistered v1.23 closed-day weekly rotation on genuine 5m history.

Offline only. Passive orders use one bar of strict trade-through, at the posted
(previous closed) price, otherwise timeout to the next observed tradable open.
Position protection is always market-priced with taker friction. Intrabar
uncertainty is handled by stop-first and never by assuming a favorable sequence.
"""

from collections import Counter
from dataclasses import dataclass, field, replace

import numpy as np
import pandas as pd
import talib

from freqtrade.strategy.cs_momentum import DAY, MAX_LEVERAGE, _Book
from freqtrade.strategy.price_action import validated_bars
from freqtrade.strategy.swing_candidate_replay import COST_PROFILES


STEP = 300
HOUR = 3600
WEEKLY = "cs_regime_weekly"
DAILY_CONTROL = "cs_regime_daily_5m"


@dataclass(frozen=True)
class WeeklyParams:
    fast_days: int = 21
    slow_days: int = 60
    vol_days: int = 30
    ema_fast: int = 20
    ema_slow: int = 50
    initial_atr: float = 2.5
    profit_r: float = 2.5
    trail_atr: float = 3.0

    def __post_init__(self):
        if not (
            0 < self.fast_days < self.slow_days
            and self.vol_days > 1
            and 0 < self.ema_fast < self.ema_slow
            and min(self.initial_atr, self.profit_r, self.trail_atr) > 0
        ):
            raise ValueError("Invalid weekly parameters")

    @property
    def windows(self):
        return self.fast_days, self.slow_days, self.vol_days, self.ema_fast, self.ema_slow


DEFAULT_WEEKLY_PARAMS = WeeklyParams()
DAILY_PARAMS = replace(DEFAULT_WEEKLY_PARAMS, fast_days=7, slow_days=21, vol_days=14)


def _daily_source(market):
    hourly = validated_bars(
        market.candles, last_open=market.candles.date.iloc[-1], interval=pd.Timedelta(hours=1)
    )
    if not hourly.date.diff().iloc[1:].eq(pd.Timedelta(hours=1)).all():
        raise ValueError("Incomplete hourly history")
    grouped = hourly.set_index("date").resample("1D")
    daily = grouped.agg({"close": "last", "high": "max", "low": "min"}).loc[grouped.size().eq(24)]
    daily.index += pd.Timedelta(days=1)
    return daily


def _features(daily, rates, p):
    price = daily.close.astype(float)
    vol = price.pct_change(fill_method=None).rolling(p.vol_days).std()
    score = (
        0.5 * price.pct_change(p.fast_days, fill_method=None)
        + 0.5 * price.pct_change(p.slow_days, fill_method=None)
    ) / vol.where(vol > 0)
    atr = talib.ATR(
        daily.high.to_numpy(float), daily.low.to_numpy(float), price.to_numpy(float), 14
    )
    efast = talib.EMA(price.to_numpy(float), p.ema_fast)
    eslow = talib.EMA(price.to_numpy(float), p.ema_slow)
    regimes = np.select(
        [(price > eslow) & (efast > eslow), (price < eslow) & (efast < eslow), np.isfinite(eslow)],
        [1, -1, 0],
        default=0,
    )
    known = rates.reindex(daily.index, method="ffill", tolerance=pd.Timedelta(hours=8))
    for stamp, s, v, atr_i, rate, regime in zip(
        daily.index, score, vol, atr, known, regimes, strict=True
    ):
        yield int(stamp.timestamp()), (float(s), float(v), float(rate), float(atr_i), int(regime))


@dataclass
class WeeklyPanel:
    coins: tuple
    begin: int
    indexing: pd.DatetimeIndex
    bars: np.ndarray  # [execution bar, coin, OHLCV]
    source_days: tuple
    rates: tuple
    exact_funding: dict
    inner_funding: dict
    cache: dict = field(default_factory=dict)

    def daily(self, params):
        if params.windows not in self.cache:
            result = {}
            for j, (daily, rate) in enumerate(zip(self.source_days, self.rates, strict=True)):
                for ts, values in _features(daily, rate, params):
                    result.setdefault(ts, {})[j] = values
            self.cache[params.windows] = result
        return self.cache[params.windows]


def _admit_execution(frame):
    checked = validated_bars(
        frame, last_open=frame.date.iloc[-1], interval=pd.Timedelta(seconds=STEP)
    )
    if not checked.date.diff().iloc[1:].eq(pd.Timedelta(seconds=STEP)).all():
        raise ValueError("Incomplete 5m execution history")
    if not np.isfinite(checked.volume).all() or (checked.volume < 0).any():
        raise ValueError("Invalid 5m volume")
    return checked


def prepare_weekly(markets, execution_5m, params=DEFAULT_WEEKLY_PARAMS):
    """Retain the full real execution grid and cache only causally closed features."""
    coins = tuple(sorted(markets))
    if not coins or set(coins) != set(execution_5m):
        raise ValueError("Identical hourly and 5m universes required")
    frames = {c: _admit_execution(execution_5m[c]) for c in coins}
    begin = min(x.date.iloc[0] for x in frames.values())
    end = max(x.date.iloc[-1] for x in frames.values())
    index = pd.date_range(begin, end, freq="5min", tz="UTC")
    bars = np.full((len(index), len(coins), 5), np.nan)
    exact, inner, days, rates = {}, {}, [], []
    for j, c in enumerate(coins):
        x, market = frames[c], markets[c]
        if x.date.iloc[0] != market.candles.date.iloc[0] or x.date.iloc[-1] + pd.Timedelta(
            minutes=5
        ) != market.candles.date.iloc[-1] + pd.Timedelta(hours=1):
            raise ValueError("5m and hourly coverage disagree")
        inds = index.get_indexer(x.date)
        bars[inds, j] = x[["open", "high", "low", "close", "volume"]].to_numpy(float)
        r, credit = market.funding_rates, market.funding
        if (
            r is None
            or not r.index.equals(credit.index)
            or r.index.tz is None
            or r.index.has_duplicates
            or not r.index.is_monotonic_increasing
            or not np.isfinite(r).all()
            or not np.isfinite(credit).all()
        ):
            raise ValueError("Funding requires actual rates and matched settlement mark credits")
        for timestamp, value in credit.items():
            aligned = timestamp.floor("5min")
            dest = exact if aligned == timestamp else inner
            slot = index.get_indexer([aligned])[0]
            if slot >= 0:
                row = dest.setdefault(slot, {})
                row[j] = row.get(j, 0.0) + float(value)
        days.append(_daily_source(market))
        rates.append(r)
    panel = WeeklyPanel(
        coins, int(begin.timestamp()), index, bars, tuple(days), tuple(rates), exact, inner
    )
    panel.daily(params)
    return panel


def _rank(day, side, held, *, weekly, excluded):
    ranked = sorted(
        (j for j, v in day.items() if np.isfinite(v[0]) and v[1] > 0 and v[3] > 0),
        key=lambda j: (-side * day[j][0], side * j),
    )
    if weekly:
        eligible = [
            j
            for j in ranked
            if j not in excluded
            and np.isfinite(day[j][2])
            and (day[j][2] <= 0.001 if side == 1 else day[j][2] >= -0.0005)
        ]
        kept = [j for j in ranked[:4] if j in eligible and held.get(j) == side][:3]
        return (kept + [j for j in eligible if j not in kept])[:3]
    return ranked[:3] if len(ranked) >= 3 else []


@dataclass
class _Protection:
    stop: float
    initial: float
    tp: float | None
    atr: float
    entry_cost: float
    entered_bar: int
    watermark: float
    partial_at: int | None = None
    events: list = field(default_factory=list)


@dataclass(frozen=True)
class _Order:
    side: int
    notional: float
    limit: float
    atr: float
    created: int
    passive: bool


class _Portfolio(_Book):
    """Reuse the archived round-trip ledger; attach real execution protection evidence."""

    def __init__(self, wallet, coins, variant, tier, p, keep_events):
        super().__init__(wallet, coins, variant, COST_PROFILES["taker"], keep_events)
        self.profile = COST_PROFILES[tier]
        self.tier = tier
        self.params = p
        self.weekly = variant == WEEKLY
        self.levels = {}
        self.pending = {}
        self.closing = {}
        self.counts = Counter()
        self.skipped = Counter()
        self.stats = {
            "max_pre_trade_leverage": 0.0,
            "max_post_trade_leverage": 0.0,
            "max_close_mark_leverage": 0.0,
            "max_rebalance_interfill_leverage": 0.0,
            "observed_leverage_cap_ok": True,
            "throttled_5m_bars": 0,
        }

    def mark(self, prices, ts, key):
        nav, gross = self.values(prices)
        ratio = gross / nav if nav > 0 else float("inf")
        key_max = "max_" + key + "_leverage"
        self.stats[key_max] = max(self.stats[key_max], ratio)
        if ratio > MAX_LEVERAGE * (1 + 1e-8):
            self.stats["observed_leverage_cap_ok"] = False
            count = key + "_cap_breaches"
            self.stats[count] = self.stats.get(count, 0) + 1
            self.stats.setdefault("first_" + key + "_cap_breach_utc", ts)
        return nav, gross

    def values(self, prices):
        cash = self.cash
        gross = 0.0
        for j, pos in self.positions.items():
            value = pos.qty * prices[j]
            gross += value
            cash += pos.side * (value - pos.qty * pos.avg)
        return cash, gross

    def settle_sparse(self, settled):
        if settled:
            for j, credit in settled.items():
                pos = self.positions.get(j)
                if pos is not None:
                    adj = -pos.side * pos.qty * credit
                    pos.funding += adj
                    self.cash += adj

    def event(self, j, ts, reason, delta=0.0, price=None, fee=0.0, slip=0.0, liquidity=None):
        level, pos = self.levels[j], self.positions.get(j)
        side = pos.side if pos else (1 if self.trades[-1]["side"] == "long" else -1)
        row = dict(
            time=ts,
            pair=self.coins[j],
            side="long" if side > 0 else "short",
            reason=reason,
            qty_delta=delta,
            price=price,
            fee=fee,
            slippage=slip,
            liquidity=liquidity,
            stop_price=level.stop,
            tp_price=level.tp,
            partial_time=level.partial_at,
        )
        if self.keep_events:
            if delta:
                # Base ledger already recorded this fill.
                self.events[-1].update(row)
                row = self.events[-1]
            else:
                self.events.append(row)
            level.events.append(row)

    def tx(self, j, side, qty, price, ts, reason, *, passive=False, nav=None):
        cost = self.cost
        rate = self.profile
        fee, slip = (
            (
                (rate.tp_fee, rate.tp_slip)
                if reason == "partial_tp"
                else (rate.entry_fee, rate.entry_slip)
            )
            if passive
            else (cost.market_fee, cost.market_slip)
        )
        self.cost = replace(cost, market_fee=fee, market_slip=slip) if passive else cost
        try:
            super().fill(j, side, qty, price, ts, reason, nav)
        finally:
            self.cost = cost
        self.counts["maker_fills" if passive else "taker_fills"] += 1
        self.counts[reason] += 1
        self.event(
            j,
            ts,
            reason,
            qty,
            price,
            abs(qty) * price * fee,
            abs(qty) * price * slip,
            "maker" if passive else "taker",
        )
        if j not in self.positions:
            level = self.levels.pop(j)
            self.trades[-1].update(
                initial_stop_price=level.initial,
                initial_tp_price=level.tp,
                initial_stop=level.initial,
                last_stop_price=level.stop,
                entry_atr=level.atr,
                partial_time=level.partial_at,
                partial_price=level.tp if level.partial_at is not None else None,
                events=level.events,
            )

    def enter(self, j, order, price, ts, bar, prices, limit_lev, reason, *, passive=False):
        nav, gross = self.values(prices)
        costs = (
            self.profile.entry_fee + self.profile.entry_slip
            if passive
            else self.cost.market_fee + self.cost.market_slip
        )
        available = (limit_lev * nav - gross) / (1 + limit_lev * costs)
        # The passive order size was fixed at posting. Never choose its size
        # using the later close that merely confirms its fill. A timeout market
        # order may instead resize from the actual open's known free budget.
        notional = order.notional if passive else min(order.notional, available)
        if notional <= 1e-10 * max(nav, 1):
            self.skipped["no_free_risk_budget"] += 1
            return
        dist = self.params.initial_atr * order.atr if self.weekly else 3.0 * order.atr
        if self.weekly:
            dist = min(dist, 0.10 * price)
        stop = price - order.side * dist
        tp = price + order.side * self.params.profit_r * dist if self.weekly else None
        if dist <= 0 or (self.weekly and min(stop, tp) <= 0):
            raise ValueError("Invalid initial risk distance")
        self.levels[j] = _Protection(stop, stop, tp, order.atr, costs, bar, price)
        self.tx(j, order.side, notional / price, price, ts, reason, passive=passive, nav=nav)
        # Use execution price for the just-filled coin, observable marks for old holdings.
        marks = prices.copy()
        marks[j] = price
        a, b = self.mark(marks, ts, "rebalance_interfill")
        if a <= 0 or (not passive and b > MAX_LEVERAGE * a * (1 + 1e-8)):
            raise RuntimeError("Increasing fill exceeded hard leverage cap")

    def exit(self, j, price, ts, reason):
        pos = self.positions[j]
        self.tx(j, pos.side, -pos.qty, price, ts, reason, nav=pos.nav)

    def partial(self, j, ts):
        level, pos = self.levels[j], self.positions[j]
        level.partial_at = ts
        self.tx(
            j,
            pos.side,
            -pos.qty * 0.5,
            level.tp,
            ts,
            "partial_tp",
            passive=self.tier != "taker",
            nav=pos.nav,
        )
        # Remaining units break even after their allocated entry fees/slippage and
        # their eventual market exit. Starting risk and half-TP are not reset.
        d = pos.side
        exit_cost = self.cost.market_fee + self.cost.market_slip
        be = pos.avg * (1 + d * level.entry_cost) / (1 - d * exit_cost)
        level.stop = max(level.stop, be) if d == 1 else min(level.stop, be)
        level.watermark = level.tp
        self.event(j, ts, "breakeven_update")


def _is_monday(ts):
    # Unix epoch Thursday; UTC Monday is day modulo 7 == 4.
    return (ts // DAY) % 7 == 4


def _stop_or_tp_open(book, bar, ts, prices, volume):
    stopped = set()
    for j, pos in list(book.positions.items()):
        if not volume[j] > 0:
            continue
        level = book.levels[j]
        if pos.side * (prices[j] - level.stop) <= 0:
            book.exit(j, prices[j], ts, "gap_stop")
            book.mark(prices, ts, "rebalance_interfill")
            stopped.add(j)
        elif (
            book.weekly
            and level.partial_at is None
            and level.entered_bar != bar
            and pos.side * (prices[j] - level.tp) > 0
        ):
            book.partial(j, ts)
            book.mark(prices, ts, "rebalance_interfill")
    return stopped


def _intrabar(book, bar, ts, high, low, volume):
    for j, pos in list(book.positions.items()):
        if not volume[j] > 0:
            continue
        level = book.levels[j]
        bad, good = (low[j], high[j]) if pos.side == 1 else (high[j], low[j])
        if pos.side * (bad - level.stop) <= 0:
            reason = "trail" if level.partial_at is not None or not book.weekly else "initial_stop"
            book.exit(j, level.stop, ts, reason)
        elif (
            book.weekly
            and level.partial_at is None
            and level.entered_bar != bar
            and pos.side * (good - level.tp) > 0
        ):
            book.partial(j, ts)


def _update_trail(book, high, low, ts, known, bar):
    for j, pos in book.positions.items():
        level = book.levels[j]
        if book.weekly and level.partial_at is None:
            continue
        if level.partial_at == ts - 1 or level.entered_bar == bar:
            continue  # Do not assume the intrabar extreme was after the half TP.
        d = pos.side
        level.watermark = max(level.watermark, high[j]) if d == 1 else min(level.watermark, low[j])
        if not book.weekly and ts % (4 * HOUR):
            continue
        atr = known.get(j, (0, 0, 0, level.atr))[3]
        if not np.isfinite(atr) or atr <= 0:
            raise ValueError("Missing closed daily trailing ATR")
        target = level.watermark - d * book.params.trail_atr * atr
        if d * (target - level.stop) > 0:
            level.stop = target
            book.event(j, ts, "trail_update")


def _close_due(book, prices, volume, ts):
    for j, reason in list(book.closing.items()):
        if j not in book.positions:
            del book.closing[j]
        elif volume[j] > 0:
            book.exit(j, prices[j], ts, reason)
            book.mark(prices, ts, "rebalance_interfill")
            del book.closing[j]


def _weekly_midweek(book, side, prices, volume, ts):
    for j, pos in book.positions.items():
        if pos.side != side:
            book.closing[j] = "regime_exit"
    if not side or any(o.side != side for o in book.pending.values()):
        book.pending.clear()
    _close_due(book, prices, volume, ts)


def _daily_plan(book, day, side, ts, prices, previous, volume, lev, excluded, clock):
    if book.weekly and not _is_monday(ts):
        _weekly_midweek(book, side, prices, volume, ts)
        return
    book.pending.clear()
    held = {j: p.side for j, p in book.positions.items()}
    picks = _rank(day, side, held, weekly=book.weekly, excluded=excluded) if side else []
    for j, pos in book.positions.items():
        if j not in picks or pos.side != side:
            book.closing[j] = "regime_exit" if pos.side != side else "rebalance_exit"
    _close_due(book, prices, volume, ts)
    if not picks:
        book.skipped["no_eligible_basket_or_flat"] += 1
        return
    if book.closing:
        book.skipped["awaiting_mandatory_exit"] += 1
        return
    clock.observe(book.values(prices)[0])
    targets = _allocate_targets(book, picks, day, prices, volume, lev, ts, clock)
    for j in picks:
        if j not in book.positions:
            if not np.isfinite(previous[j]) or previous[j] <= 0:
                book.skipped["missing_closed_reference"] += 1
                continue
            book.pending[j] = _Order(
                side, targets[j], previous[j], day[j][3], ts, book.tier != "taker"
            )


def _allocate_targets(book, picks, day, prices, volume, lev, ts, clock):
    base_lev = lev
    lev = clock.budget(base_lev)
    inv = {j: 1.0 / day[j][1] for j in picks}
    nav, gross = book.values(prices)
    k = book.cost.market_fee + book.cost.market_slip
    if book.weekly:
        # Preserve all retained quantities except mandatory leverage reduction.
        _resize_risk(book, lev, prices, volume, ts)
        nav, gross = book.values(prices)
        clock.observe(nav)
        if clock.budget(base_lev) < lev:
            lev = clock.budget(base_lev)
            _resize_risk(book, lev, prices, volume, ts)
            nav, gross = book.values(prices)
        new_picks = [j for j in picks if j not in book.positions]
        free = max(0.0, (lev * nav - gross) / (1 + lev * k))
        planned = lev * nav * sum(inv[j] for j in new_picks) / sum(inv.values())
        allocation = min(free, planned)
        targets = {j: allocation * inv[j] / sum(inv[i] for i in new_picks) for j in new_picks}
    else:
        # Match the archived daily reweighting at fee-adjusted market target
        # sizes. For passive fills this reserves the more expensive cost.
        post = nav
        current = {j: p.qty * prices[j] for j, p in book.positions.items()}
        weights = {j: w / sum(inv.values()) for j, w in inv.items()}
        for _ in range(8):
            post = nav - k * sum(
                abs(lev * post * w - current.get(j, 0)) for j, w in weights.items()
            )
        targets = {j: lev * post * w for j, w in weights.items()}
        _daily_resize(book, targets, prices, volume, ts)
    return targets


def _daily_resize(book, targets, prices, volume, ts):
    # Retain 1.22 daily target reweights. All reductions happen before additions.
    for reduce in (True, False):
        for j, pos in list(book.positions.items()):
            if not volume[j] > 0:
                continue
            delta = (targets[j] / prices[j]) - pos.qty
            if abs(delta) <= 1e-12 or (delta < 0) != reduce:
                continue
            if delta > 0:
                nav, gross = book.values(prices)
                delta = min(
                    delta,
                    max(0.0, MAX_LEVERAGE * nav - gross)
                    / ((1 + MAX_LEVERAGE * 0.0011) * prices[j]),
                )
            if abs(delta) <= 1e-12:
                continue
            book.tx(j, pos.side, delta, prices[j], ts, "rebalance_resize", nav=pos.nav)
            a, b = book.mark(prices, ts, "rebalance_interfill")
            if delta > 0 and b > MAX_LEVERAGE * a * (1 + 1e-8):
                raise RuntimeError("Daily resize crossed hard leverage cap")


def _resize_risk(book, cap, prices, volume, ts):
    nav, gross = book.values(prices)
    if gross <= cap * nav * (1 + 1e-10):
        return
    if nav <= 0 or any(not volume[j] > 0 for j in book.positions):
        raise ValueError("Cannot restore leverage limit on this execution open")
    k = book.cost.market_fee + book.cost.market_slip
    # Solve for target gross after the fees of reducing each current leg pro rata.
    keep = (cap * (nav - k * gross)) / (gross * (1 - cap * k))
    if not 0 < keep < 1:
        raise ValueError("Non-positive portfolio after deleveraging")
    for j, pos in list(book.positions.items()):
        book.tx(j, pos.side, -pos.qty * (1 - keep), prices[j], ts, "risk_resize", nav=pos.nav)
        book.mark(prices, ts, "rebalance_interfill")


def _enter_due(book, prices, volume, ts, bar, cap):
    for j, order in list(book.pending.items()):
        if not volume[j] > 0 or (order.passive and ts == order.created):
            continue
        reason = "entry_timeout" if order.passive else "entry_market"
        book.enter(j, order, prices[j], ts, bar, prices, cap, reason)
        del book.pending[j]


def _passives(book, opening, high, low, close, volume, ts, bar, cap):
    # At the actual close of the ORDER bar, strict trade-through confirms the
    # passive fill (not queue priority, nor favorable price improvement).
    for j, order in list(book.pending.items()):
        if not order.passive or order.created != ts or not volume[j] > 0:
            continue
        worst = low[j] if order.side == 1 else high[j]
        if order.side * (worst - order.limit) >= 0:
            continue
        stamp = ts + STEP - 1
        book.enter(j, order, order.limit, stamp, bar, close, cap, "entry_limit", passive=True)
        del book.pending[j]
        if j in book.positions:
            level = book.levels[j]
            if order.side * (worst - level.stop) <= 0:
                gap = order.side * (opening[j] - level.stop) <= 0
                book.exit(
                    j,
                    opening[j] if gap else level.stop,
                    stamp,
                    "gap_stop" if gap else "initial_stop",
                )


def _validate_replay(panel, start, end, variant, tier, leverage, wallet):
    if (
        start >= end
        or start % HOUR
        or end % HOUR
        or variant not in (WEEKLY, DAILY_CONTROL)
        or tier not in COST_PROFILES
        or leverage not in (1.0, 1.5)
        or not np.isfinite(wallet)
        or wallet <= 0
    ):
        raise ValueError("Invalid v1.23 replay configuration")
    left, right = (start - panel.begin) // STEP, (end - panel.begin) // STEP
    if left < 0 or right > len(panel.indexing):
        raise ValueError("Execution tape lacks replay boundaries")
    for j in range(len(panel.coins)):
        if (
            not np.isfinite(panel.bars[right - 1, j, 3])
            and np.isfinite(panel.bars[left:right, j, 3]).any()
        ):
            raise ValueError("Unexpected delisting or incomplete 5m execution")
    btc = next(
        (j for j, x in enumerate(panel.coins) if x.split("/")[0] in ("BTC", "BTCUSDT")), None
    )
    if btc is None:
        raise ValueError("BTC closed-day regime unavailable")
    return left, right, btc


@dataclass
class _Clock:
    peak: float
    slowed: bool = False
    applied_slowed: bool = False

    def observe(self, nav):
        if nav > self.peak:
            self.peak, self.slowed = nav, False
        elif nav < 0.88 * self.peak:
            self.slowed = True

    def budget(self, leverage):
        return leverage * (0.5 if self.slowed else 1.0)


def _step(panel, k, ts, book, calendar, btc, day, clock, lev, terminal):
    opening, high, low, close, volume = panel.bars[k].T
    book.settle_sparse(panel.exact_funding.get(k))
    nav, _ = book.mark(opening, ts, "pre_trade")
    clock.observe(nav)
    excluded = _stop_or_tp_open(book, k, ts, opening, volume)
    _close_due(book, opening, volume, ts)
    clock.observe(book.values(opening)[0])
    if ts % DAY == 0:
        day = calendar.get(ts, {})
        prev = panel.bars[k - 1, :, 3] if k else np.full(len(panel.coins), np.nan)
        _daily_plan(
            book,
            day,
            day.get(btc, (0, 0, 0, 0, 0))[4],
            ts,
            opening,
            prev,
            volume,
            lev,
            excluded,
            clock,
        )
    clock.observe(book.values(opening)[0])
    budget = clock.budget(lev)
    cap = budget if clock.slowed and not clock.applied_slowed else MAX_LEVERAGE
    _resize_risk(book, cap, opening, volume, ts)
    clock.observe(book.values(opening)[0])
    budget = clock.budget(lev)
    _enter_due(book, opening, volume, ts, k, budget)
    nav, gross = book.mark(opening, ts, "post_trade")
    clock.applied_slowed = clock.slowed
    if gross > MAX_LEVERAGE * nav * (1 + 1e-8):
        raise RuntimeError("Post-open leverage exceeds cap")
    book.settle_sparse(panel.inner_funding.get(k))
    _intrabar(book, k, ts + STEP - 1, high, low, volume)
    _passives(book, opening, high, low, close, volume, ts, k, budget)
    nav, _ = book.mark(close, ts + STEP, "close_mark")
    if not terminal:
        _update_trail(book, high, low, ts + STEP, calendar.get(ts + STEP, day), k)
    if terminal:
        for j in list(book.positions):
            if not volume[j] > 0:
                raise ValueError("Terminal close lacks an observed trade")
            book.exit(j, close[j], ts + STEP - 1, "end_of_study")
            book.mark(close, ts + STEP - 1, "rebalance_interfill")
        nav = book.cash
    if not np.isfinite(nav) or nav <= 0:
        raise ValueError("Nonpositive or unmarkable 5m portfolio")
    return nav, day


def replay_weekly(
    panel,
    start_epoch,
    end_epoch,
    tier,
    *,
    leverage=1.0,
    wallet=1000.0,
    params=DEFAULT_WEEKLY_PARAMS,
    variant=WEEKLY,
    keep_events=False,
):
    """Continuous 5m-marked account; returned 1h NAV is a comparable downsample."""
    start, end = int(start_epoch), int(end_epoch)
    left, right, btc = _validate_replay(panel, start, end, variant, tier, leverage, wallet)
    if variant == DAILY_CONTROL:
        params = DAILY_PARAMS
    calendar = panel.daily(params)
    book = _Portfolio(float(wallet), panel.coins, variant, tier, params, keep_events)
    clock = _Clock(wallet)
    navs = np.empty(right - left + 1)
    navs[0] = wallet
    day = {}
    for i, k in enumerate(range(left, right)):
        ts = start + i * STEP
        # A flat book with no pending orders cannot change between daily decisions.
        if not book.positions and not book.pending and ts % DAY:
            nav = book.cash
        else:
            nav, day = _step(
                panel, k, ts, book, calendar, btc, day, clock, leverage, k + 1 == right
            )
        navs[i + 1] = nav
        book.stats["throttled_5m_bars"] += int(clock.slowed)
        clock.observe(nav)
    if book.positions or not np.isclose(
        navs[-1], wallet + sum(t["net"] for t in book.trades), atol=1e-7, rtol=1e-10
    ):
        raise RuntimeError("Weekly ledger does not reconcile")
    book.stats.update(
        fills=book.fills,
        turnover_usdt=book.turnover,
        closed_episodes=len(book.trades),
        market_fee=book.cost.market_fee,
        market_slip=book.cost.market_slip,
        requested_cost_tier=tier,
        execution_step_seconds=STEP,
        throttled_hours=book.stats["throttled_5m_bars"] / 12.0,
        maker_fills=book.counts["maker_fills"],
        taker_fills=book.counts["taker_fills"],
        entry_timeout_count=book.counts["entry_timeout"],
        entry_limit_count=book.counts["entry_limit"],
        fill_reasons=dict(book.counts),
    )
    index = pd.date_range(pd.Timestamp(start, unit="s", tz="UTC"), periods=len(navs), freq="5min")
    curve = pd.Series(navs, index=index, name="equity")
    return dict(
        equity=curve.iloc[::12],
        equity_5m=curve,
        trades=book.trades,
        skipped=dict(book.skipped),
        diagnostics=book.stats,
        events=book.events,
    )
