"""Choose on development data only. Evaluation never refits, rescales or changes thresholds."""

from itertools import product

import numpy as np
import pandas as pd

from freqtrade.strategy.swing_factors import FEATURES, probabilities
from scripts.swing_study.replay import REWARDS, STOPS, accepted


MIN_TRAIN_TRADES = 15  # per market
MIN_FIT = 250
MIN_CHECK = 80
RULES = tuple(product((65, 70, 75, 80), (70, 80, 90), ("cross", "weakening", "any")))


def rule_mask(frame, rule):
    rsi, k, macd = rule
    mask = (
        (frame.peak_rsi >= rsi)
        & (frame.peak_k >= k)
        & (frame.k_drop > 0)
        & (frame.j_change < 0)
        & frame.regime.isin(["down", "range"])
    )
    if macd == "cross":
        mask &= frame.macd_cross.eq(1)
    elif macd == "weakening":
        mask &= frame.macd_change < 0
    elif macd != "any":
        raise ValueError("Unknown MACD condition")
    return mask.to_numpy()


def scan(training):
    """Cache 36 entry masks and 16 exits. Rank on the weaker coin after a second slip charge."""
    masks = {
        coin: [rule_mask(run.events, rule) for rule in RULES]
        for coin, run in training.items()
        if not run.events.empty
    }
    rows = []
    for stop, reward in product(STOPS, REWARDS):
        markets = {}
        for coin, replay in training.items():
            if replay.events.empty:
                continue
            result = replay.outcomes[stop, reward]
            markets[coin] = (
                replay.events.closed_at.to_numpy(),
                result.free_at.to_numpy(),
                (result.net - result.slippage).to_numpy(),
            )
        for ri, rule in enumerate(RULES):
            row = dict(zip(("rsi", "k", "macd"), rule, strict=True), stop=stop, reward=reward)
            score = []
            for coin in training:
                if coin not in markets:
                    row[f"{coin}_n"] = 0
                    row[f"{coin}_stress"] = 0.0
                    continue
                entry, free, net = markets[coin]
                kept = accepted(entry, free, masks[coin][ri])
                profit = float(net[kept].sum())
                row[f"{coin}_n"] = len(kept)
                row[f"{coin}_stress"] = profit
                if len(kept) >= MIN_TRAIN_TRADES:
                    score.append(profit / np.sqrt(len(kept)))
            row["score"] = min(score) if score and len(score) == len(training) else None
            rows.append(row)
    table = pd.DataFrame(rows)
    enough = table.score.notna()
    if not enough.any():
        return table, None
    chosen = rows[table.score.idxmax()]
    return table, ((chosen["rsi"], chosen["k"], chosen["macd"]), (chosen["stop"], chosen["reward"]))


def fit(train):
    """Fixed ridge logistic regression by Newton updates. No hyperparameter search."""
    if len(train) < MIN_FIT or train.down.nunique() < 2:
        return None
    x = train[list(FEATURES)].to_numpy(dtype=float)
    y = train.down.to_numpy(dtype=float)
    mean, scale = x.mean(axis=0), x.std(axis=0)
    scale[scale < 1e-8] = 1
    x = np.column_stack([np.ones(len(y)), np.clip((x - mean) / scale, -4, 4)])
    weights = np.zeros(x.shape[1])
    ridge = np.eye(len(weights)) * 25
    ridge[0, 0] = 0
    for _ in range(40):
        prob = 1 / (1 + np.exp(-np.clip(x @ weights, -30, 30)))
        gradient = x.T @ (prob - y) + ridge @ weights
        hessian = (x.T * (prob * (1 - prob))) @ x + ridge
        delta = np.linalg.solve(hessian, gradient)
        weights -= delta
        if np.abs(delta).max() < 1e-8:
            break
    else:
        raise ArithmeticError("Short score did not converge")
    return {
        "mean": mean.tolist(),
        "scale": scale.tolist(),
        "weights": weights[1:].tolist(),
        "bias": float(weights[0]),
        "base": float(y.mean()),
        "n": len(train),
    }


def evaluate(frame, model):
    """Measure calibration and error against the frozen training prevalence."""
    result = {
        "n": len(frame),
        "brier": None,
        "constant": None,
        "skill": None,
        "calibration": None,
        "passes": False,
    }
    if not model or frame.empty:
        return result
    scores = probabilities(frame, model)
    actual = frame.down.to_numpy()
    brier = float(np.mean((actual - scores) ** 2))
    constant = float(np.mean((actual - model["base"]) ** 2))
    skill = 1 - brier / constant
    bins = np.minimum(9, (scores * 10).astype(int))
    calibration = sum(abs((scores - actual)[bins == i].sum()) for i in range(10)) / len(actual)
    result.update(
        brier=brier,
        constant=constant,
        skill=skill,
        calibration=float(calibration),
        passes=bool(len(actual) >= MIN_CHECK and skill > 0 and calibration <= 0.05),
    )
    return result
