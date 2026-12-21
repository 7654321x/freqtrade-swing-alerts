"""Run the browser-independent, public-data alert service."""

import sys
from pathlib import Path


if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from freqtrade.rpc.alert_notifier import main


if __name__ == "__main__":
    raise SystemExit(main())
