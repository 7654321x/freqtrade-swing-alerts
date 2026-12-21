"""Absolute stop prices shared by paper trading and the independent short replay."""

import numpy as np


def atr_stop_prices(entry, atr, *, is_short, stop_mult, breakeven_r, fee_open, fee_close, stop_cap):
    """Return initial stop, activation and fee-neutral stop for a linear contract.

    R is the actual capped risk. Require enough favorable movement to cover both
    fees before arming the stop. Slippage, funding and gap risk are not covered.
    """
    direction = -1 if is_short else 1
    risk = np.minimum(atr * stop_mult, entry * stop_cap)
    initial = entry - direction * risk
    neutral = entry * (1 + direction * fee_open) / (1 - direction * fee_close)
    trigger = entry + direction * np.maximum(risk * breakeven_r, np.abs(neutral - entry))
    return initial, trigger, neutral
