"""Shared command-line inputs for public Binance USD-M data and offline studies."""

import argparse
import re
from pathlib import Path


PROJECT = Path(__file__).resolve().parents[2]
DATA = PROJECT / "user_data/data/swing"
FRAMES = ("5m", "15m", "1h", "4h", "1d")
PAIRS = ("BTC/USDT:USDT", "ETH/USDT:USDT")


def positive(value: str) -> int:
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("Expected a positive integer")
    return number


def contract(value: str) -> str:
    symbol = value.strip().upper()
    # Only literal contracts, never Freqtrade regular expressions or spot pairs.
    if symbol.endswith("/USDT:USDT"):
        symbol = symbol.removesuffix("/USDT:USDT")
    else:
        symbol = symbol.removesuffix("USDT")
    if not re.fullmatch(r"[A-Z0-9]{1,20}", symbol):
        raise argparse.ArgumentTypeError(f"Invalid USDT perpetual: {value}")
    return f"{symbol}/USDT:USDT"
