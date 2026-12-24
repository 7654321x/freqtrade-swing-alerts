"""Closed-candle momentum for the read-only swing study. One instance per continuous run."""

import numpy as np
import talib


MACD_FAST, MACD_SLOW, MACD_SIGNAL = 12, 26, 9


def kdj_lines(bars_low, bars_high, close):
    """Shared for a single chart and for independent columns of event windows."""
    low = bars_low.rolling(9).min()
    spread = bars_high.rolling(9).max() - low
    rsv = ((close - low) * 100 / spread).mask(spread.eq(0), 50)
    k = rsv.ewm(alpha=1 / 3, adjust=False).mean()
    d = k.ewm(alpha=1 / 3, adjust=False).mean()
    return k, d, 3 * k - 2 * d


def macd_lines(close):
    """First-close EMA seed and unscaled histogram, matching the swing chart."""
    dif = (
        close.ewm(span=MACD_FAST, adjust=False).mean()
        - close.ewm(span=MACD_SLOW, adjust=False).mean()
    )
    dea = dif.ewm(span=MACD_SIGNAL, adjust=False).mean()
    return dif, dea, dif - dea


def macd_points(times, lines):
    # The 26th close is the first of nine signal samples. Restart after every gap.
    start = MACD_SLOW + MACD_SIGNAL - 2
    return [
        [times[i], *(round(float(line[i]), 8) for line in lines)] for i in range(start, len(times))
    ]


class Momentum:
    def __init__(self, bars):
        k, d, j = kdj_lines(bars.low, bars.high, bars.close)
        self.k, self.d, self.j = k.to_numpy(), d.to_numpy(), j.to_numpy()
        self.rsi = talib.RSI(bars.close.to_numpy(dtype=float), timeperiod=14)
        dif, dea, histogram = macd_lines(bars.close)
        self.dif, self.dea = dif.to_numpy(), dea.to_numpy()
        self.histogram = histogram.to_numpy()
        self.times = [int(date.timestamp()) for date in bars.date]

    def series(self, start):
        # Skip pre-roll. A hole in the input starts a new warm-up, including RSI.
        return [
            [self.times[i], *(round(float(line[i]), 4) for line in self.lines)]
            for i in range(start, len(self.k))
        ]

    def macd_series(self):
        return macd_points(self.times, (self.dif, self.dea, self.histogram))

    @property
    def lines(self):
        return self.k, self.d, self.j, self.rsi

    def reading(self, i, top):
        """A K turn within two bars, still moving with J at this close. RSI is evidence only."""
        sign = -1 if top else 1
        k, d, j, rsi = self.lines
        moving = sign * (k[i] - k[i - 1]) > 0 and sign * (j[i] - j[i - 1]) > 0
        turned = sign * (k[i - 1] - k[i - 2]) <= 0 or sign * (k[i - 2] - k[i - 3]) <= 0
        gap = sign * (k[i] - d[i])
        prior_gap = sign * (k[i - 1] - d[i - 1])
        return {
            "turn": bool(moving and turned),
            "rsi_agrees": bool(sign * (rsi[i] - rsi[i - 1]) > 0),
            "cross": bool(gap > 0 >= prior_gap),
            "widening": bool(gap > prior_gap > 0),
            "narrowing": bool(prior_gap < gap <= 0),
            "now": [round(float(line[i]), 4) for line in self.lines],
            "before": [round(float(line[i - 1]), 4) for line in self.lines],
        }

    def compare(self, current, previous, top):
        """Compare K at the two actual price extremes, using only a known prior fractal."""
        if previous is None or not np.isfinite(self.k[previous.at]):
            return None
        sign = 1 if top else -1
        old, new = self.k[previous.at], self.k[current.at]
        divergence = sign * (current.price - previous.price) > 0 and sign * (new - old) < 0
        return {
            "time": self.times[previous.at],
            "price": float(previous.price),
            "previous_k": round(float(old), 4),
            "pivot_k": round(float(new), 4),
            "divergence": bool(divergence),
        }
