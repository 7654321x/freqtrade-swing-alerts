"""Historical cross-sectional perpetual-futures research. No trading/broker interface.

Decisions use completed UTC days; the 4h tactical layer updates trailing stops after
each completed 4h block. A stop can execute against a later hourly candle. All
rotation, resize, gap-stop and terminal fills pay the 1.21 market fee AND slippage
regardless of cost scenario. Hourly OHLC cannot establish queue position, tick-level
leverage, liquidation, or the exact order of an intrabar stop and a settlement.
"""

from collections import Counter
from dataclasses import dataclass, field

import numpy as np
import pandas as pd
import talib

from freqtrade.strategy.price_action import validated_bars
from freqtrade.strategy.swing_candidate_replay import COST_PROFILES


HOUR = 3600
DAY = HOUR * 24
MAX_LEVERAGE = 2.5
VARIANTS = ("cs_neutral_1d", "cs_regime_4h_1d_neutral", "cs_regime_4h_1d_flat")


@dataclass(frozen=True)
class MomentumParams:
    fast_days: int = 7
    slow_days: int = 21
    vol_days: int = 14
    short_funding_floor: float = -0.0005
    long_funding_ceiling: float = 0.001
    trail_atr: float = 3.0

    def __post_init__(self):
        if not 0 < self.fast_days < self.slow_days or self.vol_days < 2:
            raise ValueError("Invalid momentum/volatility windows")
        if not self.short_funding_floor < 0 < self.long_funding_ceiling or self.trail_atr <= 0:
            raise ValueError("Invalid funding or trailing threshold")

    @property
    def windows(self):
        return self.fast_days, self.slow_days, self.vol_days


DEFAULT_PARAMS = MomentumParams()


@dataclass
class MomentumPanel:
    coins: tuple
    index: pd.DatetimeIndex
    windows: tuple
    opening: np.ndarray
    high: np.ndarray
    low: np.ndarray
    close: np.ndarray
    volume: np.ndarray
    opening_credit: np.ndarray
    intrabar_credit: np.ndarray
    daily: dict


def _daily(bars, p):
    by_day = bars.set_index("date").resample("1D")
    # Only complete days, never partial listing days or the unclosed right edge.
    days = by_day.agg({"close": "last", "high": "max", "low": "min"}).loc[by_day.size().eq(24)]
    days.index += pd.Timedelta(days=1)
    price = days.close.astype(float)
    vol = price.pct_change(fill_method=None).rolling(p.vol_days).std()
    days["vol"] = vol
    days["score"] = (
        0.5 * price.pct_change(p.fast_days, fill_method=None)
        + 0.5 * price.pct_change(p.slow_days, fill_method=None)
    ) / vol.where(vol > 0)
    days["atr"] = talib.ATR(
        days.high.to_numpy(float), days.low.to_numpy(float), price.to_numpy(float), timeperiod=14
    )
    e20 = talib.EMA(price.to_numpy(float), timeperiod=20)
    e50 = talib.EMA(price.to_numpy(float), timeperiod=50)
    days["regime"] = np.select(
        [(price > e50) & (e20 > e50), (price < e50) & (e20 < e50), np.isfinite(e50)],
        ["bull", "bear", "transition"],
        default="warmup",
    )
    return days


def _add_market(panel, j, market, p, features):
    bars = market.candles
    bars = validated_bars(bars, last_open=bars.date.iloc[-1], interval=pd.Timedelta(hours=1))
    if not bars.date.diff().iloc[1:].eq(pd.Timedelta(hours=1)).all():
        raise ValueError("Missing hourly market candle within admitted history")
    v = bars.volume.to_numpy(float)
    if not np.isfinite(v).all() or (v < 0).any():
        raise ValueError("Invalid market volume")
    inds = panel.index.get_indexer(bars.date)
    for name, col in (
        ("opening", "open"),
        ("high", "high"),
        ("low", "low"),
        ("close", "close"),
        ("volume", "volume"),
    ):
        getattr(panel, name)[inds, j] = bars[col].to_numpy(float)
    rates, credit = market.funding_rates, market.funding
    if (
        rates is None
        or rates.index.tz is None
        or not rates.index.equals(credit.index)
        or not rates.index.is_monotonic_increasing
        or rates.index.has_duplicates
        or not np.isfinite(rates).all()
        or not np.isfinite(credit).all()
    ):
        raise ValueError("Funding needs matching, unique, chronological settled rates and marks")
    aligned = rates.index.floor("h")
    locs = panel.index.get_indexer(aligned)
    exact = aligned == rates.index
    for arr, sel in [(panel.opening_credit, exact), (panel.intrabar_credit, ~exact)]:
        keep = sel & (locs >= 0)
        np.add.at(arr[:, j], locs[keep], credit.to_numpy(float)[keep])
    days = _daily(bars, p)
    # Latest actually settled rate, not the nominal period or the next scheduled rate.
    known = rates.reindex(days.index, method="ffill", tolerance=pd.Timedelta(hours=8))
    days["rate"] = known
    for row in days.itertuples():
        feature = features.setdefault(int(row.Index.timestamp()), {})
        feature[j] = (float(row.score), float(row.vol), float(row.rate), float(row.atr), row.regime)


def prepare_momentum(markets, params=DEFAULT_PARAMS):
    """Return shared causal inputs. A missing pre-listing bar remains missing."""
    coins = tuple(sorted(markets))
    if not coins:
        raise ValueError("Empty market panel")
    begin = min(markets[c].candles.date.iloc[0] for c in coins)
    last = max(markets[c].candles.date.iloc[-1] for c in coins)
    idx = pd.date_range(begin, last, freq="h").tz_convert("UTC")
    shape = (len(idx), len(coins))
    panel = MomentumPanel(
        coins,
        idx,
        params.windows,
        *(np.full(shape, np.nan) for _ in range(5)),
        np.zeros(shape),
        np.zeros(shape),
        {},
    )
    for j, c in enumerate(coins):
        _add_market(panel, j, markets[c], params, panel.daily)
    return panel


def _legs(rank, held, data, p):
    """Keep eligible incumbents inside their third-rank buffer, then fill vacancies."""

    def choose(order, sign, exclude):
        eligible = [
            j
            for j in order
            if j not in exclude
            and np.isfinite(data[j][2])
            and (
                data[j][2] <= p.long_funding_ceiling
                if sign == 1
                else data[j][2] >= p.short_funding_floor
            )
        ]
        keep = [j for j in eligible if j in order[:3] and held.get(j) == sign][:2]
        return (keep + [j for j in eligible if j not in keep])[:2]

    longs = choose(rank, 1, set())
    shorts = choose(rank[::-1], -1, set(longs))
    return (longs, shorts) if len(longs) == len(shorts) == 2 else ([], [])


def _targets(data, held, p, variant, btc_idx):
    regime = data.get(btc_idx, (0, 0, 0, 0, "warmup"))[4]
    rank = sorted(
        (j for j, v in data.items() if np.isfinite(v[0]) and v[1] > 0),
        key=lambda j: (-data[j][0], j),
    )
    is_b1 = variant == "cs_neutral_1d"
    if is_b1 or (regime == "transition" and variant.endswith("_neutral")):
        longs, shorts = _legs(rank, held, data, p)
        long_budget = short_budget = 0.5 if is_b1 else 0.25
        tactical = False
    elif regime in ("bull", "bear") and len(rank) >= 3:
        longs = rank[:3] if regime == "bull" else []
        shorts = rank[:-4:-1] if regime == "bear" else []
        long_budget = short_budget = 1.0
        tactical = True
    else:
        return {}, False, regime
    weights = {}
    for leg, scale in [(longs, long_budget), (shorts, -short_budget)]:
        inv = [1 / data[j][1] for j in leg]
        weights.update({j: scale * s / sum(inv) for j, s in zip(leg, inv, strict=True)})
    return weights, tactical, regime


@dataclass
class _Position:
    side: int
    start: int
    nav: float
    first_price: float
    qty: float = 0.0
    avg: float = 0.0
    entered: float = 0.0
    units: float = 0.0
    exited: float = 0.0
    gross: float = 0.0
    fees: float = 0.0
    slip: float = 0.0
    funding: float = 0.0
    stop: float | None = None
    watermark: float | None = None


@dataclass
class _Book:
    cash: float
    coins: tuple
    variant: str
    cost: object
    keep_events: bool
    positions: dict = field(default_factory=dict)
    trades: list = field(default_factory=list)
    events: list = field(default_factory=list)
    fills: int = 0
    turnover: float = 0.0
    interfill_max_leverage: float = 0.0
    interfill_cap_breaches: int = 0
    first_interfill_cap_breach_utc: int | None = None

    def nav(self, prices):
        return self.cash + sum(
            p.side * p.qty * (prices[j] - p.avg) for j, p in self.positions.items()
        )

    def fill(self, j, side, delta, price, ts, reason, nav):
        if not np.isfinite(price) or price <= 0:
            raise ValueError("Cannot execute against a missing or invalid bar")
        pos = self.positions.setdefault(j, _Position(side, ts, nav, price))
        if side != pos.side:
            raise ValueError("Cannot net independent opposing holds within one episode")
        value = abs(delta) * price
        fee, slip = value * self.cost.market_fee, value * self.cost.market_slip
        self.cash -= fee + slip
        pos.fees += fee
        pos.slip += slip
        self.fills += 1
        self.turnover += value
        if self.keep_events:
            self.events.append(
                dict(
                    time=ts,
                    pair=self.coins[j],
                    side="long" if side > 0 else "short",
                    qty_delta=delta,
                    price=price,
                    reason=reason,
                    fee=fee,
                    slippage=slip,
                )
            )
        old_qty = pos.qty
        if delta > 0:
            pos.avg = (pos.avg * old_qty + value) / (old_qty + delta)
            pos.entered += value
            pos.units += delta
        else:
            if -delta > old_qty * (1 + 1e-12):
                raise ValueError("Exit quantity exceeds position")
            gross = side * (-delta) * (price - pos.avg)
            pos.gross += gross
            self.cash += gross
            pos.exited += value
        pos.qty = old_qty + delta
        if delta < 0 and -delta == old_qty:
            self.trades.append(
                dict(
                    pair=self.coins[j],
                    engine=self.variant,
                    timeframe="1d",
                    side="long" if side > 0 else "short",
                    entry_time=pos.start,
                    exit_time=ts,
                    entry_price=pos.entered / pos.units,
                    exit_price=pos.exited / pos.units,
                    exit_reason=reason,
                    qty=pos.units,
                    first_entry_price=pos.first_price,
                    last_exit_price=price,
                    notional=pos.entered,
                    entry_equity=pos.nav,
                    gross=pos.gross,
                    fees=pos.fees,
                    slippage=pos.slip,
                    funding=pos.funding,
                    net=pos.gross - pos.fees - pos.slip + pos.funding,
                )
            )
            del self.positions[j]

    def record_interfill(self, prices, ts, increasing):
        gross = _gross_lev(self, prices, self.nav(prices))
        self.interfill_max_leverage = max(self.interfill_max_leverage, gross)
        if self.keep_events:
            self.events[-1]["post_fill_gross_leverage"] = gross
        if gross > MAX_LEVERAGE * (1 + 1e-8):
            # A carried-in gap may already violate the cap. Reductions must
            # still execute; a new exposure must never create or worsen it.
            self.interfill_cap_breaches += 1
            if self.first_interfill_cap_breach_utc is None:
                self.first_interfill_cap_breach_utc = ts
            if increasing:
                raise RuntimeError("Gross leverage cap exceeded by increasing rebalance fill")

    def settle(self, unit_credits):
        for j, pos in self.positions.items():
            adj = -pos.side * pos.qty * unit_credits[j]
            pos.funding += adj
            self.cash += adj


def _apply_weights(book, weights, prices, lev, ts, reason, nav):
    """Fee-adjusted targets, closing/reducing every old leg before new risk."""
    current = {j: p.side * p.qty * prices[j] for j, p in book.positions.items()}
    keys = sorted(set(weights) | set(current))
    k = book.cost.market_fee + book.cost.market_slip
    post = nav
    for _ in range(8):
        post = nav - k * sum(abs(weights.get(j, 0) * lev * post - current.get(j, 0)) for j in keys)
    if post <= 0:
        weights = {}
    targets = {j: weights.get(j, 0) * lev * post for j in keys}
    threshold = 1e-12 * max(1, nav)

    def execute(j, direction, qty_delta):
        book.fill(j, direction, qty_delta, prices[j], ts, reason, nav)
        book.record_interfill(prices, ts, qty_delta > 0)

    for j in keys:
        existing = current.get(j, 0)
        target = targets[j]
        if existing and target * existing <= 0:
            p = book.positions[j]
            execute(j, p.side, -p.qty)
            current[j] = 0
        elif existing and abs(existing) - abs(target) > threshold:
            p = book.positions[j]
            execute(j, p.side, (abs(target) - abs(existing)) / prices[j])
            current[j] = target
    for j in keys:
        target = targets[j]
        existing = current.get(j, 0)
        if abs(target) - abs(existing) > threshold:
            direction = 1 if target > 0 else -1
            execute(j, direction, (abs(target) - abs(existing)) / prices[j])


def _stops(book, prices, stamp, volume, *, high=None):
    for j, p in list(book.positions.items()):
        if p.stop is None or not volume[j] > 0:
            continue
        gap = high is None
        observed = prices[j] if gap or p.side == 1 else high[j]
        if p.side * (observed - p.stop) <= 0:
            fill = observed if gap else p.stop
            book.fill(j, p.side, -p.qty, fill, stamp, "gap_stop" if gap else "trail", p.nav)


def _set_tactical(book, tactical, day, prices, p):
    for j, pos in book.positions.items():
        if not tactical:
            pos.stop = pos.watermark = None
        elif pos.stop is None:
            atr = day[j][3]
            if not np.isfinite(atr) or atr <= 0:
                raise ValueError("Missing closed daily ATR at tactical entry")
            pos.watermark = prices[j]
            pos.stop = prices[j] - pos.side * p.trail_atr * atr


def _trailing(book, high, low, close_stamp, day, params):
    for j, pos in book.positions.items():
        if pos.watermark is None:
            continue
        side = pos.side
        pos.watermark = max(pos.watermark, high[j]) if side == 1 else min(pos.watermark, low[j])
        if close_stamp % (4 * HOUR) == 0:
            atr = day[j][3]
            candidate = pos.watermark - side * params.trail_atr * atr
            pos.stop = max(pos.stop, candidate) if side == 1 else min(pos.stop, candidate)


def _replay_setup(panel, start, end, wallet, leverage, variant, tier, params, external):
    if (
        start % HOUR
        or end % HOUR
        or end <= start
        or wallet <= 0
        or not np.isfinite(wallet)
        or not 0 < leverage <= MAX_LEVERAGE
        or variant not in VARIANTS
        or tier not in COST_PROFILES
        or panel.windows != params.windows
    ):
        raise ValueError("Invalid replay configuration or mismatched prepared feature windows")
    left = panel.index.get_indexer([pd.Timestamp(start, unit="s", tz="UTC")])[0]
    right = left + (end - start) // HOUR
    if left < 0 or right > len(panel.index):
        raise ValueError("Hourly panel does not cover replay boundaries")
    for j in range(len(panel.coins)):
        if (
            not np.isfinite(panel.close[right - 1, j])
            and np.isfinite(panel.close[left:right, j]).any()
        ):
            raise ValueError("Unspecified delisting or truncated market history")
    if external is None:
        return left, right, None
    if (
        not isinstance(external, pd.Series)
        or external.dtype != bool
        or not external.index.is_unique
    ):
        raise ValueError("External throttle must be a unique boolean Series indexed by UTC opens")
    external = external.reindex(panel.index[left:right])
    if external.isna().any():
        raise ValueError("Missing external account throttle")
    return left, right, external.to_numpy(bool)


def _rebalance(book, weights, prices, leverage, stamp, reason):
    nav = book.nav(prices)
    if nav <= 0 or not np.isfinite(nav):
        raise ValueError("Insolvent or unmarkable portfolio")
    _apply_weights(book, weights, prices, leverage, stamp, reason, nav)


def _gross_lev(book, prices, nav):
    return (
        sum(p.qty * prices[j] for j, p in book.positions.items()) / nav if nav > 0 else float("inf")
    )


def _observe_leverage(stats, key, book, prices, stamp, tape, i, offset):
    nav = book.nav(prices)
    notional = sum(p.qty * prices[j] for j, p in book.positions.items())
    gross = notional / nav if nav > 0 else float("inf")
    if tape is not None:
        tape[i, offset : offset + 2] = (nav, notional)
    stats["max_" + key + "_leverage"] = max(stats["max_" + key + "_leverage"], gross)
    if gross > MAX_LEVERAGE * (1 + 1e-8):
        stats["observed_leverage_cap_ok"] = False
        stats[key + "_cap_breaches"] = stats.get(key + "_cap_breaches", 0) + 1
        stats.setdefault("first_" + key + "_cap_breach_utc", stamp)


def _guard(book, prices, volume, cap, stamp, nav, gross):
    if gross > cap * (1 + 1e-10):
        if any(not volume[j] > 0 for j in book.positions):
            raise ValueError("Hard leverage cap cannot be restored in an untraded candle")
        weights = {j: p.side * p.qty * prices[j] / (gross * nav) for j, p in book.positions.items()}
        _rebalance(book, weights, prices, cap, stamp, "risk_resize")


def _daily_rebalance(book, day, params, btc, prices, volume, leverage, ts, skipped):
    held = {j: p.side for j, p in book.positions.items()}
    weights, tactical, _regime = _targets(day, held, params, book.variant, btc)
    if not weights:
        skipped["no_eligible_basket_or_flat"] += 1
    if any(not np.isfinite(prices[j]) for j in weights):
        raise ValueError("No observable execution open for selected member")
    # Never rerank using current-bar volume. If a required leg has no print,
    # skip this simultaneous basket rather than pretend another coin was selected.
    if any(not volume[j] > 0 for j in weights.keys() | held.keys()):
        skipped["rebalance_no_print"] += 1
        return
    _rebalance(book, weights, prices, leverage, ts, "rebalance")
    _set_tactical(book, tactical, day, prices, params)


def _finish_stats(stats, book, tier):
    cost = book.cost
    if book.interfill_cap_breaches:
        stats["observed_leverage_cap_ok"] = False
        stats["rebalance_interfill_cap_breaches"] = book.interfill_cap_breaches
        stats["first_rebalance_interfill_cap_breach_utc"] = book.first_interfill_cap_breach_utc
    stats.update(
        max_rebalance_interfill_leverage=book.interfill_max_leverage,
        fills=book.fills,
        turnover_usdt=book.turnover,
        closed_episodes=len(book.trades),
        market_fee=cost.market_fee,
        market_slip=cost.market_slip,
        requested_cost_tier=tier,
    )


def replay_momentum(
    panel,
    start_epoch,
    end_epoch,
    tier,
    *,
    variant="cs_neutral_1d",
    leverage=1.5,
    wallet=1000.0,
    params=DEFAULT_PARAMS,
    external_throttle=None,
    keep_events=False,
):
    """Hourly marked NAV plus cost-auditable round-trip episodes, not reweight fill counts.

    End is exclusive: a single terminal close uses the last available hour and is
    recorded one second before the exclusive bound. Positive funding pays shorts.
    Exact-open settlements precede orders. Settlements later inside the hour apply
    after open orders and before the modeled intrabar stop. Real tick order is unknown.
    """
    start, end = int(start_epoch), int(end_epoch)
    left, right, ext = _replay_setup(
        panel, start, end, wallet, leverage, variant, tier, params, external_throttle
    )
    cost = COST_PROFILES["taker"]
    book = _Book(float(wallet), panel.coins, variant, cost, keep_events)
    navs = np.empty(right - left + 1)
    exposure = np.empty((right - left, 6)) if ext is not None else None
    navs[0] = peak = wallet
    btc = next(
        (j for j, c in enumerate(panel.coins) if c.split("/")[0] in ("BTC", "BTCUSDT")), None
    )
    if btc is None and variant != "cs_neutral_1d":
        raise ValueError("BTC regime needs real BTC history")
    skipped = Counter()
    stats = {
        "max_post_trade_leverage": 0.0,
        "max_pre_trade_leverage": 0.0,
        "max_close_mark_leverage": 0.0,
        "observed_leverage_cap_ok": True,
        "throttled_hours": 0,
    }
    slowed = was_slowed = False
    day = {}
    for ii, k in enumerate(range(left, right)):
        ts = start + ii * HOUR
        prices = panel.opening[k]
        book.settle(panel.opening_credit[k])
        volume = panel.volume[k]
        _observe_leverage(stats, "pre_trade", book, prices, ts, exposure, ii, 0)
        _stops(book, prices, ts, volume)
        active = bool(ext[ii]) if ext is not None else slowed
        if ts % DAY == 0:
            day = panel.daily.get(ts, {})
            _daily_rebalance(
                book,
                day,
                params,
                btc,
                prices,
                volume,
                leverage * (0.5 if active else 1),
                ts,
                skipped,
            )
        cap = leverage * 0.5 if active and not was_slowed else MAX_LEVERAGE
        nav = book.nav(prices)
        _guard(book, prices, volume, cap, ts, nav, _gross_lev(book, prices, nav))
        _observe_leverage(stats, "post_trade", book, prices, ts, exposure, ii, 2)
        stats["throttled_hours"] += int(active)
        book.settle(panel.intrabar_credit[k])
        _stops(book, panel.low[k], ts + HOUR - 1, volume, high=panel.high[k])
        # At midnight the just-ended daily candle is now closed. Its ATR
        # may tighten the stop for the next hour, never the elapsed one.
        trail_day = panel.daily.get(ts + HOUR, day)
        _trailing(book, panel.high[k], panel.low[k], ts + HOUR, trail_day, params)
        _observe_leverage(stats, "close_mark", book, panel.close[k], ts + HOUR, exposure, ii, 4)
        if k + 1 == right:
            if any(not volume[j] > 0 for j in book.positions):
                raise ValueError("No observed print for terminal liquidation")
            _rebalance(book, {}, panel.close[k], leverage, ts + HOUR - 1, "end_of_study")
        now = book.nav(panel.close[k])
        if now <= 0 or not np.isfinite(now):
            raise ValueError("Observed non-positive or unmarkable hourly equity")
        navs[ii + 1] = now
        if now > peak:
            peak, slowed = now, False
        elif now < 0.88 * peak:
            slowed = True
        was_slowed = active
    if not np.isclose(navs[-1], wallet + sum(t["net"] for t in book.trades), atol=1e-7, rtol=1e-10):
        raise RuntimeError("Rotation ledger and continuous account do not reconcile")
    if stats["max_post_trade_leverage"] > MAX_LEVERAGE * (1 + 1e-8):
        raise RuntimeError("Gross leverage cap exceeded after execution")
    _finish_stats(stats, book, tier)
    index = pd.date_range(pd.Timestamp(start, unit="s", tz="UTC"), periods=len(navs), freq="h")
    result = {
        "equity": pd.Series(navs, index=index, name="equity"),
        "trades": book.trades,
        "skipped": dict(skipped),
        "diagnostics": stats,
        "events": book.events,
    }
    if exposure is not None:
        result["exposure_marks"] = pd.DataFrame(
            exposure,
            index=index[:-1],
            columns=["pre_nav", "pre_gross", "post_nav", "post_gross", "close_nav", "close_gross"],
        )
    return result


def __getattr__(name):
    # Load the new 5m weekly research engine lazily, leaving the archived
    # 1.22 daily replay's runtime and defaults untouched.
    if name in ("WeeklyParams", "DEFAULT_WEEKLY_PARAMS", "prepare_weekly", "replay_weekly"):
        from freqtrade.strategy import cs_weekly

        return getattr(cs_weekly, name)
    raise AttributeError(name)
