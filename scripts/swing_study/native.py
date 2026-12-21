"""Research-only variant and native reconciliation, kept outside the bot strategy directory."""

from pathlib import Path

import pandas as pd

from freqtrade.enums import RunMode
from freqtrade.exceptions import OperationalException
from freqtrade.strategy.price_action import BAR, price_action_4h
from freqtrade.strategy.swing_entries import top_short_events
from freqtrade.strategy.swing_factors import short_factors
from scripts.check_swing_alerts import SAMPLES
from scripts.check_swing_top_short import OUTPUT as BASELINE
from scripts.check_swing_top_short import STRATEGIES, run_period, summarize
from scripts.swing_study.history import OUTPUT
from user_data.strategies.Swing4hPaper import Swing4hTopShortPaper


class Swing4hTrendStudy(Swing4hTopShortPaper):
    """Apply the exact same adverse-trend veto as in the independent short replay."""

    def bot_start(self, **kwargs):
        super().bot_start(**kwargs)
        if self.config.get("runmode") != RunMode.BACKTEST:
            raise OperationalException("Swing4hTrendStudy is restricted to offline backtests")

    def populate_entry_trend(self, dataframe, metadata):
        frame = super().populate_entry_trend(dataframe, metadata)
        closed = frame.loc[frame.swing_closed]
        if closed.empty:
            return frame
        now = closed.date.iloc[-1] + BAR
        events = top_short_events(
            closed, price_action_4h(closed, as_of=now), as_of=now, interval=BAR
        )
        factors = short_factors(closed, events, int(BAR.total_seconds()))
        allowed = factors.index[factors.regime.isin(["range", "down"])]
        dates = pd.to_datetime(allowed, unit="s", utc=True)
        skip = frame.enter_short.eq(1) & ~frame.date.isin(dates)
        frame.loc[skip, "enter_short"] = 0
        frame.loc[skip, "enter_tag"] = ""
        frame.loc[skip, "short_skip_reason"] = "uptrend_or_unavailable"
        return frame


def verify(trades):
    """Confirm that extracting indicators did not change either reference strategy."""
    expected = pd.read_csv(BASELINE / "trades.csv")
    actual = trades.loc[trades.strategy.isin(STRATEGIES), expected.columns].reset_index(drop=True)
    for key in ["open_date", "close_date"]:
        expected[key] = pd.to_datetime(expected[key], utc=True)
    pd.testing.assert_frame_equal(actual, expected, check_dtype=False, rtol=1e-10, atol=1e-9)


if __name__ == "__main__":
    path = str(Path(__file__).resolve().parent)
    records = pd.concat(
        [
            run_period(folder, research_path=path)
            for folders in SAMPLES.values()
            for folder in folders
        ],
        ignore_index=True,
    )
    verify(records)
    OUTPUT.mkdir(parents=True, exist_ok=True)
    table = summarize(records)
    table.to_csv(OUTPUT / "native_summary.csv", index=False)
    records.loc[
        records.strategy.eq("Swing4hTrendStudy"),
        pd.read_csv(BASELINE / "trades.csv", nrows=0).columns,
    ].to_csv(OUTPUT / "native_trades.csv", index=False)
    print("Both reference ledgers match. Native Freqtrade with BTC + ETH:")
    print(table.loc[table.pair.eq("both") & table.side.eq("short")].round(3).to_string(index=False))
