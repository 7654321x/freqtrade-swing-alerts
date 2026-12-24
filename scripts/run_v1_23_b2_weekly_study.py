"""Final offline v1.23 experiment: weekly B2 vs fixed daily references.

Use --phase preview, --phase lock then --phase sealed. Opening the same
sealed cohort twice is forbidden; --resume uses only its immutable identity.
This runner never starts Freqtrade or enables a trading process.
"""

from __future__ import annotations

import argparse
import platform
import sys
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict
from pathlib import Path

import numpy as np
import pandas as pd


if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.run_v1_22_comparative_study import (
    DATA as HOURLY_DATA,
)
from scripts.run_v1_22_comparative_study import (
    SESSION as V122,
)
from scripts.run_v1_22_comparative_study import (
    STORE,
    digest,
    exclusive_worker,
    filehash,
    read,
    stamp,
    write,
)
from scripts.swing_study.inputs import PROJECT
from scripts.swing_study.regime_eval import (
    COINS,
    END,
    FRESH,
    PRIOR,
    SEALED,
    SEGMENTS,
    START,
    TIERS,
    regime_series,
    rolling_oos,
)
from scripts.swing_study.v123_weekly_eval import (
    cases,
    frequency_verified,
    gate,
    parameterize,
    sliced_metrics,
    turnover_goal,
)


DATA = PROJECT / "user_data/data/v1_23_5m"
SESSION = STORE / "v1_23_weekly"
REPORT = STORE / "v1_23_b2_weekly_report.md"
OLD_REPORT = STORE / "v1_22_comparative_report.md"
OLD_CHART = STORE / "v1_22_chart_receipt.json"
OLD_LOCK_ID = "daa07375398cb0c7cef9e043a2cce0829c5e33c18ceaa176aad13d56bf61d30d"


def archive_reference():
    """Read the actual sealed results; never rerun or migrate v1.22."""
    inputs = {
        "lock": V122 / "protocol_lock.json",
        "summary": V122 / "summary.json",
        "result": V122 / "sealed_result.json",
        "report": OLD_REPORT,
        "chart": OLD_CHART,
    }
    lock, side, raw = (read(inputs[k]) for k in ("lock", "result", "summary"))
    if (
        lock.get("lock_id") != OLD_LOCK_ID
        or digest(lock.get("protocol")) != OLD_LOCK_ID
        or side.get("lock_id") != OLD_LOCK_ID
        or raw.get("lock_id") != OLD_LOCK_ID
        or side.get("status") != "COMPLETE"
        or raw.get("status") != "COMPLETE"
        or side.get("scenario_count") != 292
    ):
        raise ValueError("v1.22 immutable reference unavailable")
    hashes = {name: filehash(path) for name, path in inputs.items()}
    if any(hashes[k] != side.get(k + "_sha256") for k in ("report", "chart", "summary")):
        raise ValueError("Prior experiment artifacts changed")
    return {
        "lock_id": OLD_LOCK_ID,
        "files": hashes,
        "models": {
            f"archive_{kind}:{leverage:g}": raw["models"][f"B:cs_regime_4h_1d_{kind}:{leverage:g}"][
                "centers"
            ]
            for kind in ("flat", "neutral")
            for leverage in (1.0, 1.5)
        },
    }


def protocol(datadir):
    import talib

    from freqtrade.strategy.cs_weekly import DAILY_PARAMS, WeeklyParams
    from scripts.download_five_minute_data import verify_manifest
    from scripts.download_multi_year_data import verify_manifest as verify_hourly

    hourly = verify_hourly(HOURLY_DATA, COINS)
    if pd.Timestamp(hourly["start"]) != START or pd.Timestamp(hourly["end_exclusive"]) != END:
        raise ValueError("Prior hourly dates changed")
    verify_manifest(datadir, COINS, hourly_datadir=HOURLY_DATA)
    old = archive_reference()
    if (
        filehash(HOURLY_DATA / "manifest.json")
        != read(V122 / "protocol_lock.json")["protocol"]["manifest_sha256"]
    ):
        raise ValueError("The 1.22 input manifest has changed")
    manifest = datadir / "manifest.json"
    paths = (
        "scripts/run_v1_23_b2_weekly_study.py",
        "scripts/download_five_minute_data.py",
        "scripts/download_multi_year_data.py",
        "scripts/run_v1_22_comparative_study.py",
        "scripts/swing_study/metrics.py",
        "scripts/swing_study/regime_eval.py",
        "scripts/swing_study/inputs.py",
        "scripts/swing_study/history.py",
        "scripts/swing_study/v123_weekly_eval.py",
        "scripts/swing_study/v123_weekly_report.py",
        "freqtrade/strategy/cs_momentum.py",
        "freqtrade/strategy/cs_weekly.py",
        "freqtrade/strategy/price_action.py",
        "freqtrade/strategy/chan_structure.py",
        "freqtrade/strategy/swing_5m_core.py",
        "freqtrade/strategy/swing_5m.py",
        "freqtrade/strategy/swing_entries.py",
        "freqtrade/strategy/chan_momentum.py",
        "freqtrade/strategy/chan_price.py",
        "freqtrade/rpc/api_server/rule_backtest.py",
        "user_data/strategies/RuleBacktestStrategy.py",
        "user_data/strategies/Swing4hPaper.py",
        "freqtrade/rpc/strategy_replay.py",
        "freqtrade/rpc/weekly_study_receipt.py",
        "freqtrade/strategy/swing_candidate_replay.py",
        "freqtrade/strategy/swing_candidates.py",
        "freqtrade/strategy/swing_factors.py",
        "scripts/check_swing_alerts.py",
        "freqtrade/rpc/study_receipt.py",
    )
    return {
        "experiment": "b2-weekly-terminal-v1.23",
        "portfolio_usdt": 1000,
        "universe": list(COINS),
        "segments": {k: [str(a), str(b)] for k, (a, b) in SEGMENTS.items()},
        "ref_protocol": OLD_LOCK_ID,
        "ref_hashes": old["files"],
        "execution": "authentic 5m OHLC, no fabricated tick or fill data",
        "hourly_manifest": filehash(HOURLY_DATA / "manifest.json"),
        "five_minute_manifest": filehash(manifest),
        "five_minute_files": {c: filehash(datadir / c / "5m.feather") for c in COINS},
        "protocol_sources": {p: filehash(PROJECT / p) for p in paths},
        "dependencies": {
            "python": platform.python_version(),
            "pandas": pd.__version__,
            "numpy": np.__version__,
            "ta-lib": talib.__version__,
        },
        "rules": {
            "fixed_week": "Mon00UTC",
            "positions": 3,
            "risk_drawdown": 0.12,
            "cap": 2.5,
            "initial_stop_max_fraction": 0.10,
            "tp_fraction": 0.5,
            "old_reference": "market fills/1h archive unchanged",
            "chart": "weekly1.0x mixed+taker predeclared center only",
            "sizing": "kept eligible incumbents and partial residuals; inverse vol new legs",
            "strict_observed_5m_dd": True,
        },
        "prespecified": [
            dict(
                asdict(c),
                parameters=asdict(
                    DAILY_PARAMS if c.strategy == "daily_5m" else parameterize(WeeklyParams(), c)
                ),
            )
            for c in cases()
        ],
        "stopping_rule": "0 through all redlines => close directional research on this dataset",
    }


def lock_protocol(folder, identity, plan):
    location = folder / "protocol_lock.json"
    if location.exists():
        old = read(location)
        if old["lock_id"] != identity or digest(old["protocol"]) != identity:
            raise ValueError("Previously locked experiment differs")
        return old
    doc = {"lock_id": identity, "protocol": plan, "locked_utc": stamp()}
    write(location, doc, exclusive=True)
    return doc


class Engine:
    def __init__(self, path, right):
        from freqtrade.strategy.cs_weekly import prepare_weekly
        from scripts.download_five_minute_data import load_candles
        from scripts.download_multi_year_data import load_market

        self.right = right
        self.index = pd.date_range(START, right, freq="h")
        self.dense_index = pd.date_range(START, right, freq="5min")
        self.market = {c: load_market(c, HOURLY_DATA, until=right) for c in COINS}
        execution = {c: load_candles(c, path, until=right) for c in COINS}
        self.regime = regime_series(self.market["BTC"])
        self.panel = prepare_weekly(self.market, execution)

    def run(self, c):
        from freqtrade.strategy.cs_weekly import WeeklyParams, replay_weekly

        params = parameterize(WeeklyParams(), c)
        variant = "cs_regime_weekly" if c.strategy == "weekly" else "cs_regime_daily_5m"
        return replay_weekly(
            self.panel,
            int(START.timestamp()),
            int(self.right.timestamp()),
            c.tier,
            leverage=c.leverage,
            params=params,
            variant=variant,
            wallet=1000,
            keep_events=c.stress == "base",
        )


_ENGINE = None


def init_engine(path, right):
    global _ENGINE
    _ENGINE = Engine(Path(path), right)


def audit(run):
    nav, rows = run["equity"], run["trades"]
    dense = run.get("equity_5m")
    if (
        not nav.index.equals(_ENGINE.index)
        or dense is None
        or not dense.index.equals(_ENGINE.dense_index)
        or not np.isfinite(dense).all()
        or not np.allclose(dense.loc[nav.index], nav, rtol=1e-10, atol=1e-9)
        or not np.isclose(nav.iat[0], 1000.0, atol=1e-8)
    ):
        raise ValueError("Continuous real 5m NAV or exact 1h comparison is absent")
    for trade in rows:
        if not np.isclose(
            trade["net"],
            trade["gross"] + trade["funding"] - trade["fees"] - trade["slippage"],
            atol=1e-7,
            rtol=1e-9,
        ):
            raise ValueError("Trade ledger not reconciled")
    if not np.isclose(nav.iat[-1], 1000.0 + sum(t["net"] for t in rows), atol=1e-6, rtol=1e-9):
        raise ValueError("Portfolio ledger not reconciled")


def clean_events(run):
    """Actual nonzero executions; display/stop update records are not turnover."""
    return [e for e in run.get("events", []) if abs(e.get("qty_delta", 0.0)) > 0]


def receipts_for(run, c, folder):
    d = run.get("diagnostics", {})
    nav, dense = run["equity"], run["equity_5m"]
    rows = run["trades"]
    spans = {k: v for k, v in SEGMENTS.items() if v[1] <= _ENGINE.right}
    base = c.stress == "base"
    fills = clean_events(run)
    metrics_run = dict(run, events=fills)
    result = {
        "case": asdict(c),
        "name": c.name,
        "cap_verified": d.get("observed_leverage_cap_ok") is True,
        "periods": {
            k: sliced_metrics(metrics_run, *v, _ENGINE.regime, detail=base)
            for k, v in spans.items()
        },
    }
    if base:
        result["diagnostics"] = {
            k: v
            for k, v in d.items()
            if isinstance(v, (str, int, float, bool, np.number)) or v is None
        }
        for label, (left, right) in spans.items():
            lo, hi = int(left.timestamp()), int(right.timestamp())
            ev = [
                e
                for e in fills
                if lo <= e["time"] < hi or (right == _ENGINE.right and e["time"] == hi)
            ]
            result["periods"][label]["fill_reasons"] = dict(Counter(e["reason"] for e in ev))
        if "Fresh" in spans:
            result["pre_prior"] = sliced_metrics(run, FRESH, PRIOR, _ENGINE.regime, detail=False)
            result["fresh_folds"] = rolling_oos(run, FRESH, SEALED)
        ledger = folder / "ledger"
        ledger.mkdir(parents=True, exist_ok=True)
        artifacts = [
            ledger / (c.name + suffix)
            for suffix in (".json", ".feather", ".5m.feather", ".fills.json")
        ]
        write(artifacts[0], rows)
        nav.rename("equity").rename_axis("date").reset_index().to_feather(artifacts[1])
        dense.rename("equity").rename_axis("date").reset_index().to_feather(artifacts[2])
        write(artifacts[3], fills)
        result["artifacts"] = {p.name: filehash(p) for p in artifacts}
    return result


def worker(job):
    case, folder, ident, resume = job
    rec = folder / "receipts"
    final = rec / (case.name + ".json")
    started = rec / (case.name + ".started.json")
    if final.exists():
        old = read(final)
        if (
            old["lock_id"] != ident
            or old["name"] != case.name
            or digest(old["result"]) != old["sha256"]
        ):
            raise ValueError("Corrupt scenario receipt " + case.name)
        return case.name
    if started.exists():
        old = read(started)
        if not resume or old["lock_id"] != ident:
            raise RuntimeError("Interrupted same-cohort job; use --resume " + case.name)
        suffix = stamp().replace(":", "-")
        write(rec / "interruptions" / (case.name + "." + suffix + ".json"), old, exclusive=True)
    write(started, {"name": case.name, "lock_id": ident, "started_utc": stamp()})
    run = _ENGINE.run(case)
    audit(run)
    r = receipts_for(run, case, folder)
    write(
        final,
        {
            "name": case.name,
            "lock_id": ident,
            "result": r,
            "sha256": digest(r),
            "completed_utc": stamp(),
        },
    )
    return case.name


def publish(folder, ident, wanted, final):  # noqa: C901
    from scripts.swing_study.v123_weekly_report import render

    archived = archive_reference()
    groups = {}
    chart = {}
    for case in wanted:
        x = read(folder / "receipts" / (case.name + ".json"))
        r = x["result"]
        if x["lock_id"] != ident or x["name"] != case.name or digest(r) != x["sha256"]:
            raise ValueError("Corrupt scenario " + case.name)
        row = groups.setdefault(
            case.model, {"centers": {}, "stress": {}, "cap_verified": {}, "extra": {}}
        )
        row["cap_verified"][case.name] = r["cap_verified"]
        for seg, v in r["periods"].items():
            if case.stress == "base":
                row["centers"].setdefault(seg, {})[case.tier] = v
            else:
                row["stress"].setdefault(seg, {})[case.stress] = v
        if case.stress != "base":
            continue
        for fname, h in r["artifacts"].items():
            if filehash(folder / "ledger" / fname) != h:
                raise ValueError("Corrupt ledger " + fname)
        row["extra"][case.tier] = {
            k: r[k] for k in ("diagnostics", "pre_prior", "fresh_folds") if k in r
        }
        if case.leverage == 1 and case.strategy == "weekly" and case.tier in ("mixed", "taker"):
            chart[case.tier] = read(folder / "ledger" / (case.name + ".json"))
    goals = {}
    promoted = []
    for leverage in (1.0, 1.5):
        name = f"weekly:{leverage:g}"
        weekly = groups[name]
        daily = groups[f"daily_5m:{leverage:g}"]
        old = archived["models"][f"archive_flat:{leverage:g}"]
        goals[name] = {
            seg: {
                tier: turnover_goal(
                    weekly["centers"][seg][tier], daily["centers"][seg][tier], old[seg][tier]
                )
                for tier in TIERS
            }
            for seg in weekly["centers"]
        }
        if final:
            weekly["promotion"] = gate(weekly["centers"], weekly["stress"], weekly["cap_verified"])
            weekly["frequency_goal_verified"] = frequency_verified(goals[name])
            weekly["eligible_for_paper"] = (
                weekly["promotion"]["passed"] and weekly["frequency_goal_verified"]
            )
            if weekly["eligible_for_paper"]:
                promoted.append(name)
    out = {
        "lock_id": ident,
        "status": "COMPLETE" if final else "PREVIEW_ONLY",
        "scenario_count": len(wanted),
        "models": groups,
        "archived_daily": archived["models"],
        "turnover_goals": goals,
        "archived_reference_id": archived["lock_id"],
        "completed_utc": stamp(),
    }
    if final:
        out["promoted"] = promoted
        out["decision"] = "paper_candidate_only" if promoted else "CLOSED_DIRECTIONAL_RESEARCH"
    report = REPORT if final else folder / "preview.md"
    write(folder / "summary.json", out)
    report.write_text(render(out), encoding="utf-8")
    if final:
        from freqtrade.rpc.weekly_study_receipt import emit_weekly_receipt

        emit_weekly_receipt(
            folder / "chart_receipt.json",
            lock_id=ident,
            start=int(START.timestamp()),
            end=int(END.timestamp()),
            ledgers=chart,
        )
        side = {
            "status": "COMPLETE",
            "lock_id": ident,
            "completed_utc": out["completed_utc"],
            "scenario_count": len(wanted),
            "report_sha256": filehash(report),
            "summary_sha256": filehash(folder / "summary.json"),
            "chart_sha256": filehash(folder / "chart_receipt.json"),
        }
        write(folder / "sealed_result.json", side, exclusive=True)
    return out


def verify_completed(folder, ident):
    done = read(folder / "sealed_result.json")
    if done["lock_id"] != ident or done["status"] != "COMPLETE":
        raise ValueError("Mismatched final receipt")
    for name, path in (
        ("report", REPORT),
        ("summary", folder / "summary.json"),
        ("chart", folder / "chart_receipt.json"),
    ):
        if filehash(path) != done[name + "_sha256"]:
            raise ValueError("Completed artifacts changed; will not compute sealed outcome again")
    return read(folder / "summary.json")


def launch(path, ident, phase, workers, resume):
    final = phase == "sealed"
    right = END if final else SEALED if phase == "preview" else FRESH
    folder = SESSION if final else SESSION / f"{phase}_{ident[:12]}"
    wanted = [c for c in cases() if final or c.stress == "base"]
    with exclusive_worker(folder):
        if final and (folder / "sealed_result.json").exists():
            return verify_completed(folder, ident)
        if final:
            marker = folder / "sealed_opened.json"
            if marker.exists():
                if not resume or read(marker).get("lock_id") != ident:
                    raise ValueError("One sealed experiment only; --resume same locked cohort")
            else:
                write(marker, {"lock_id": ident, "opened_utc": stamp()}, exclusive=True)
        jobs = [(c, folder, ident, resume) for c in wanted]
        if workers == 1:
            init_engine(path, right)
            for i, j in enumerate(jobs, 1):
                print(f"{i}/{len(jobs)}", worker(j), flush=True)
        else:
            with ProcessPoolExecutor(
                max_workers=workers, initializer=init_engine, initargs=(path, right)
            ) as pool:
                for i, name in enumerate(pool.map(worker, jobs, chunksize=1), 1):
                    print(f"{i}/{len(jobs)}", name, flush=True)
        if digest(protocol(path)) != ident:
            raise ValueError("Data/source/reference changed during experiment")
        return publish(folder, ident, wanted, final)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--phase", choices=("dev", "preview", "lock", "sealed", "all"), default="all")
    p.add_argument("--workers", type=int, default=1)
    p.add_argument("--datadir", type=Path, default=DATA)
    p.add_argument("--resume", action="store_true")
    args = p.parse_args(argv)
    if not 1 <= args.workers <= 6:
        p.error("Workers must be 1-6.")
    path = args.datadir.resolve()
    plan = protocol(path)
    ident = digest(plan)
    print("PROTOCOL_ID", ident, flush=True)
    if args.phase in ("dev", "preview", "all"):
        phase = "preview" if args.phase == "all" else args.phase
        evidence = SESSION / f"{phase}_{ident[:12]}" / "protocol.json"
        if not evidence.exists():
            write(evidence, {"lock_id": ident, "protocol": plan}, exclusive=True)
        if args.phase != "all" or not evidence.with_name("summary.json").exists():
            launch(path, ident, phase, args.workers, args.resume)
        if args.phase != "all":
            return 0
    evidence = SESSION / f"preview_{ident[:12]}" / "summary.json"
    prior = read(evidence) if evidence.exists() else {}
    if (
        prior.get("status") != "PREVIEW_ONLY"
        or prior.get("lock_id") != ident
        or prior.get("scenario_count") != sum(c.stress == "base" for c in cases())
    ):
        raise ValueError("Complete matching Dev/Fresh preview before locking Sealed")
    if args.phase == "sealed" and not (SESSION / "protocol_lock.json").exists():
        raise ValueError("Run --phase lock before opening Sealed")
    lock_protocol(SESSION, ident, plan)
    if args.phase != "lock":
        launch(path, ident, "sealed", args.workers, args.resume)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
