from unittest import TestCase

import pandas as pd

from freqtrade.rpc.chan_market import chan_snapshot
from freqtrade.strategy.chan_nesting import nested_early_signals, parent_watch_zones
from tests.strategy.test_chan_signals import sample


class NestingTests(TestCase):
    def test_five_pivots_cooldown_and_stronger_extreme_in_both_directions(self):
        start = pd.Timestamp("2026-01-01", tz="UTC")
        step = pd.Timedelta("15min")
        for side, sign in [("top", 1), ("bottom", -1)]:
            prices = [100 + sign * n for n in [0, 1, 2, 8, 2, 7, 2, 7, 2, 9, 2, 10, 2]]
            bars = pd.DataFrame(
                dict(
                    date=pd.date_range(start, periods=len(prices), freq=step),
                    open=prices,
                    close=prices,
                )
            )
            bars["high"], bars["low"] = bars.close + 0.1, bars.close - 0.1
            bands = [(side, kind, 89, 111, 111) for kind in ("primary", "overlap")]
            base = int(start.timestamp())
            parent = dict(timeframe="1h", bands={base + i * 3600: bands for i in range(4)})
            events = nested_early_signals(parent, bars, step, start + len(bars) * step)
            # 5 is too soon, 7 exactly one hour, 9 stronger, 11 same parent as 9.
            self.assertEqual([e["pivot_time"] for e in events], [base + i * 900 for i in (3, 7, 9)])
            for i in range(3, len(bars)):
                cutoff = start + i * step
                self.assertEqual(
                    nested_early_signals(parent, bars, step, cutoff),
                    [e for e in events if e["confirmed_at"] <= cutoff.timestamp()],
                )

    def test_confirmed_child_uses_only_bands_known_at_pivot(self):
        start = pd.Timestamp("2026-01-01", tz="UTC")
        step = pd.Timedelta("15min")
        zone = dict(zd=100, zg=115, gg=120, dd=95, status="broken_down")
        bands = parent_watch_zones([zone], [], 2)
        parent = dict(timeframe="1h", bands={int(start.timestamp()): bands})
        bars = pd.DataFrame(
            dict(
                date=pd.date_range(start, periods=4, freq=step),
                open=[96, 99, 97, 96],
                high=[97, 99.5, 98, 103],
                low=[95, 98, 96, 95],
                close=[96, 99, 97, 101],
            )
        )
        end = start + 3 * step

        def read():
            return nested_early_signals(parent, bars, step, end)

        self.assertEqual(nested_early_signals(parent, bars, step, end - step), [])
        (event,) = read()
        self.assertEqual(
            (event["kind"], event["parent_zone_kind"], event["invalidation_price"]),
            ("nested_top_short", "3S_zone", 100),
        )
        bars.loc[3, "high"] = 1000
        self.assertEqual(read(), [event])
        bars.loc[1, "high"] = 108
        self.assertEqual(read(), [])
        bars.loc[1, "high"] = 99.5
        bars.loc[2, ["high", "close"]] = [99, 99]
        self.assertEqual(read(), [])
        self.assertEqual(parent_watch_zones([zone], [], float("nan")), [])

    def test_parent_future_and_live_prices_never_change_confirmed_nested_events(self):
        bars, step, _ = sample(seconds=3600)
        child = {}
        for b in bars.itertuples():
            for i, delta in enumerate([0, 0.1, -0.1, 0]):
                c = b.close + delta
                child[int(b.date.timestamp()) + i * 900] = (c, c + 0.05, c - 0.05, c)
        end = bars.date.iloc[-3] + step * 0.8
        first = chan_snapshot(bars, "1h", end, lower=child)
        self.assertTrue(first["chan_nested"])
        bars.loc[bars.date >= end.floor(step), "high"] = 4000
        second = chan_snapshot(bars, "1h", end, lower=child)
        for key in ("chan_price", "chan_signals", "chan_nested"):
            self.assertEqual(first[key], second[key])
        full = chan_snapshot(bars, "1h", bars.date.iloc[-1] + step, lower=child)
        self.assertEqual(
            first["chan_nested"],
            [p for p in full["chan_nested"] if p["confirmed_at"] <= end.timestamp()],
        )
