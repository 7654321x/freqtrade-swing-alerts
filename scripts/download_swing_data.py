"""Initialize or refresh complete UTC days of public Binance USD-M history."""

import argparse
import os
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path


if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.swing_study.inputs import DATA, FRAMES, PAIRS, PROJECT, contract, positive


TEMPLATE = PROJECT / "user_data/config-swing4h-dryrun.example.json"


def coverage(datadir, pairs, *, requested=None):
    import pandas as pd

    for pair in pairs:
        prefix = pair.split("/")[0] + "_USDT_USDT-"
        for suffix in [*(f"{tf}-futures" for tf in FRAMES), "1h-mark", "1h-funding_rate"]:
            path = datadir / "futures" / (prefix + suffix + ".feather")
            dates = pd.read_feather(path, columns=["date"]).date if path.exists() else None
            if dates is None or dates.empty:
                yield path.name, None, None
            else:
                step = "8h" if suffix == "1h-funding_rate" else suffix.split("-")[0]
                delta = pd.Timedelta(step.replace("d", "D"))
                if requested is not None:
                    start, end = requested
                    segment = dates.loc[(dates >= start) & (dates < end)]
                    gaps = segment.diff().dropna()
                    if suffix == "1h-funding_rate":
                        complete = (
                            not segment.empty
                            and segment.iloc[0] - start < delta
                            and end - segment.iloc[-1] <= delta
                            and gaps.gt(pd.Timedelta(0)).all()
                            and gaps.le(delta).all()
                        )
                    else:
                        complete = (
                            not segment.empty
                            and segment.iloc[0] == start
                            and segment.iloc[-1] == end - delta
                            and gaps.eq(delta).all()
                        )
                    if not complete:
                        yield path.name, None, None
                        continue
                yield path.name, dates.iloc[0], dates.iloc[-1] + delta


def download(pairs, days, datadir, preview=False):
    pairs = list(dict.fromkeys(pairs))
    end = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    start = end - timedelta(days=days)
    command = [
        sys.executable,
        "-m",
        "freqtrade",
        "download-data",
        "--config",
        str(TEMPLATE),
        "--trading-mode",
        "futures",
        "--no-parallel-download",
        "--datadir",
        str(datadir),
        "--timeframes",
        *FRAMES,
        "--pairs",
        *pairs,
        "--timerange",
        f"{start:%Y%m%d}-{end:%Y%m%d}",
    ]
    # Prepend alone would never update the right edge of existing data.
    backfill = any(first is not None and first > start for _, first, _ in coverage(datadir, pairs))
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("FREQTRADE__")}
    for args in [command + ["--prepend"], command] if backfill else [command]:
        print(subprocess.list2cmdline(args), flush=True)
        if not preview:
            result = subprocess.run(args, cwd=PROJECT, env=env)
            if result.returncode:
                print(f"Freqtrade download failed (exit {result.returncode}).", file=sys.stderr)
                return result.returncode
    if preview:
        return 0
    missing = [
        name
        for name, first, stop in coverage(datadir, pairs, requested=(start, end))
        if first is None or first > start or stop < end
    ]
    if missing:
        print("Missing or incomplete history: " + ", ".join(missing), file=sys.stderr)
        return 1
    print(f"History ready: {len(pairs)} contracts, {days} UTC days in {datadir}")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pairs", nargs="+", type=contract, default=PAIRS)
    parser.add_argument("--days", type=positive, default=365)
    parser.add_argument("--datadir", type=Path, default=DATA)
    parser.add_argument("--preview", action="store_true", help="Print commands without downloading")
    args = parser.parse_args(argv)
    return download(args.pairs, args.days, args.datadir.resolve(), args.preview)


if __name__ == "__main__":
    raise SystemExit(main())
