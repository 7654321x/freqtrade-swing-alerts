"""Run v1.22 offline, with predeclared alternatives and one version-bound sealed cohort.

Examples: python scripts/run_v1_22_comparative_study.py --phase preview
          python scripts/run_v1_22_comparative_study.py --phase lock
          python scripts/run_v1_22_comparative_study.py --phase sealed --workers 2
Never uses exchange credentials, trading APIs, bot settings, or a live order path.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import sys
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from contextlib import contextmanager
from dataclasses import asdict, replace
from datetime import UTC, datetime
from functools import lru_cache
from pathlib import Path
from uuid import uuid4

import numpy as np
import pandas as pd


if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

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
    Model,
    first_cost_matrix,
    funding_contrast,
    gate,
    models,
    period_metrics,
    regime_series,
    replay_joint,
    rolling_oos,
    stress_name,
    stresses,
)


STORE = PROJECT / "user_data/study_reports"
DATA = PROJECT / "user_data/data/v1_22"
SESSION = STORE / "v1_22"
RUNNER = Path(__file__).resolve()
LEGACY = STORE / "quant_upgrade_1224/portfolio_20261224T072259212906Z/summary.json"
PORTFOLIO = {
    "funding_reversal_1h": Model("A", "1h", 0.0075, True),
    "funding_reversal_4h": Model("A", "4h", 0.0075, True),
    "cs_neutral_1d": Model("B", "cs_neutral_1d", 1.5, True),
    "cs_regime_4h_1d": Model("B", "cs_regime_4h_1d_neutral", 1.5, True),
}


def scalar(x):
    if isinstance(x, np.generic):
        return x.item()
    if isinstance(x, (pd.Timestamp, Path)):
        return str(x)
    raise TypeError(type(x).__name__)


def encoded(obj):
    return json.dumps(
        obj,
        sort_keys=True,
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
        default=scalar,
    ).encode()


def digest(obj):
    return hashlib.sha256(encoded(obj)).hexdigest()


def filehash(path):
    with Path(path).open("rb") as fd:
        return hashlib.file_digest(fd, "sha256").hexdigest()


def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def write(path, obj, *, exclusive=False):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    content = encoded(obj)
    if exclusive:
        with path.open("xb") as fd:
            fd.write(content)
            fd.flush()
            os.fsync(fd.fileno())
        return
    tmp = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    with tmp.open("xb") as fd:
        fd.write(content)
        fd.flush()
        os.fsync(fd.fileno())
    tmp.replace(path)


def stamp():
    return datetime.now(UTC).isoformat()


@contextmanager
def exclusive_worker(folder):
    """Kernel owned lock: crashes release the lock, not its durable evidence."""
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / ".runner.lock").open("a+b") as fd:
        if fd.tell() == 0:
            fd.write(b"0")
            fd.flush()
        fd.seek(0)
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(fd.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(fd.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            yield
        finally:
            fd.seek(0)
            if os.name == "nt":
                msvcrt.locking(fd.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(fd.fileno(), fcntl.LOCK_UN)


def scenarios(model):
    return [(tier, None) for tier in TIERS] + [("mixed", v) for v in stresses(model)]


def protocol(datadir):
    """Hash actual data bytes without evaluating outcome data or candidate returns."""
    import talib

    paths = {
        "scripts/download_multi_year_data.py",
        "freqtrade/rpc/study_receipt.py",
        "scripts/check_swing_alerts.py",
        "scripts/swing_study/regime_eval.py",
        "scripts/run_v1_22_comparative_study.py",
        "scripts/swing_study/history.py",
        "scripts/swing_study/metrics.py",
        "scripts/swing_study/inputs.py",
        "scripts/swing_study/v122_report.py",
    }
    # Bind local feature, indicator, replay and matcher implementation, not only
    # entry wrappers. A changed execution input must not unlock new experiments.
    paths.update(
        "freqtrade/strategy/" + n + ".py"
        for n in (
            "chan_momentum",
            "chan_price",
            "chan_structure",
            "cs_momentum",
            "funding_reversal",
            "price_action",
            "swing_5m_core",
            "swing_candidate_replay",
            "swing_candidates",
            "swing_entries",
            "swing_factors",
        )
    )
    from scripts.download_multi_year_data import verify_manifest

    certified = verify_manifest(datadir, COINS)
    if (
        pd.Timestamp(certified["start"]) != START
        or pd.Timestamp(certified["end_exclusive"]) != END
        or {x["coin"] for x in certified["coins"]} != set(COINS)
    ):
        raise ValueError("Historical coverage differs from declared research window or universe")
    data = {
        f"{coin['coin']}/{fname}": sha
        for coin in certified["coins"]
        for fname, sha in coin["file_sha256"].items()
    }
    manifest = datadir / "manifest.json"
    return {
        "experiment": "v1.22-preregistered",
        "initial_wallet": 1000,
        "start": str(START),
        "fresh": str(FRESH),
        "sealed": str(SEALED),
        "end_exclusive": str(END),
        "coins": list(COINS),
        "resolution": "1h executable bars; daily portfolio MTM and hourly DD",
        "risk": {
            "gross_cap": 2.5,
            "latch_dd": 0.12,
            "recovery": "strict new high",
            "combination": "fixed independent 500+500 wallets, joint risk control",
        },
        "scenarios": {
            m.name: [(tier, stress_name(s)) for tier, s in scenarios(m)] for m in models()
        },
        "promotion": (
            "both periods: taker net>0; Mixed Calmar>=1.5, PF>=1.35, DD<=25%; "
            "all OAT positive & >=half Calmar, >=2 regimes profitable; cap evidence"
        ),
        "legacy_report_sha256": filehash(LEGACY) if LEGACY.exists() else None,
        "dependencies": {
            "python": platform.python_version(),
            "numpy": np.__version__,
            "pandas": pd.__version__,
            "ta-lib": talib.__version__,
        },
        "sources": {path: filehash(PROJECT / path) for path in sorted(paths)},
        "data_files": data,
        "manifest_sha256": filehash(manifest),
    }


def setup_lock(folder, datadir):
    plan = protocol(datadir)
    ident = digest(plan)
    path = folder / "protocol_lock.json"
    if path.is_file():
        saved = read(path)
        if digest(saved.get("protocol")) != ident or saved.get("lock_id") != ident:
            raise ValueError(
                "Locked code, data or predeclared scenarios changed; refusing sealed evaluation"
            )
        return saved
    saved = {"lock_id": ident, "created_utc": stamp(), "protocol": plan}
    write(path, saved, exclusive=True)
    return saved


def keyfile(model, tier, stress):
    return f"{model.name}_{tier}_{stress_name(stress)}".replace(":", "_").replace("*", "_")


def bump(params, stress, family):
    if stress is None or stress[0] != family:
        return params
    _, field, scale = stress
    val = getattr(params, field)
    new = val * scale
    if isinstance(val, int):
        new = max(1, int(np.floor(new + 0.5)))
    return replace(params, **{field: new})


class Engine:
    def __init__(self, datadir, right):
        from scripts.download_multi_year_data import load_market

        self.right = right
        self.lo, self.hi = int(START.timestamp()), int(right.timestamp())
        self.index = pd.date_range(START, right, freq="h")
        self.markets = {c: load_market(c, datadir, until=right) for c in COINS}
        self.regimes = regime_series(self.markets["BTC"])
        self.funding_tapes = {}
        self.momentum = lru_cache(maxsize=3)(self._momentum)

    def funding(self, tf):
        from freqtrade.strategy.funding_reversal import prepare_funding_reversal

        if tf not in self.funding_tapes:
            self.funding_tapes[tf] = [
                prepare_funding_reversal(m, coin, tf) for coin, m in self.markets.items()
            ]
        return self.funding_tapes[tf]

    def _momentum(self, params):
        from freqtrade.strategy.cs_momentum import prepare_momentum

        return prepare_momentum(self.markets, params=params)

    def run(self, m, tier, stress):
        from freqtrade.strategy.cs_momentum import MomentumParams, replay_momentum
        from freqtrade.strategy.funding_reversal import FundingParams, replay_funding_reversal
        from freqtrade.strategy.swing_candidate_replay import replay_candidates

        ap = bump(FundingParams(), stress, "A")
        bp = bump(MomentumParams(), stress, "B")
        if m.kind == "legacy":
            return replay_candidates(
                [t.base for t in self.funding("1h")],
                self.lo,
                self.hi,
                tier,
                risk_pct=m.size,
                wallet=1000,
            )
        if m.kind in ("A", "unfiltered"):
            return replay_funding_reversal(
                self.funding(m.variant),
                self.lo,
                self.hi,
                tier,
                risk_pct=m.size,
                filtered=m.kind == "A",
                params=ap,
                wallet=1000,
            )
        if m.kind == "B":
            return replay_momentum(
                self.momentum(bp),
                self.lo,
                self.hi,
                tier,
                variant=m.variant,
                leverage=m.size,
                wallet=1000,
                params=bp,
                keep_events=stress is None,
            )
        tf, variant = m.variant.split("+")
        tapes, panel = self.funding(tf), self.momentum(bp)
        return replay_joint(
            self.index,
            lambda mode: replay_funding_reversal(
                tapes,
                self.lo,
                self.hi,
                tier,
                risk_pct=0.0075,
                filtered=True,
                params=ap,
                wallet=500,
                external_throttle=mode,
            ),
            lambda mode: replay_momentum(
                panel,
                self.lo,
                self.hi,
                tier,
                variant=variant,
                leverage=1.5,
                params=bp,
                wallet=500,
                external_throttle=mode,
            ),
        )


_ENGINE = None


def start_worker(datadir, right):
    global _ENGINE
    _ENGINE = Engine(Path(datadir), right)


def caseworker(job):  # noqa: C901
    model, tier, stress, folder, lock_id, resume = job
    receipts = folder / "receipts"
    name = keyfile(model, tier, stress)
    path = receipts / f"{name}.json"
    started = receipts / f"{name}.started.json"
    if path.exists():
        item = read(path)
        if (
            item["lock_id"] != lock_id
            or item["name"] != name
            or digest(item["result"]) != item["sha256"]
        ):
            raise ValueError("Damaged or mismatched scenario receipt " + name)
        return name
    if started.exists():
        prior = read(started)
        if not resume or prior["lock_id"] != lock_id:
            raise RuntimeError("Incomplete prior attempt, use same-lock recovery: " + name)
        # A deterministic replay of an interrupted scenario is recorded explicitly.
        (receipts / "interruptions").mkdir(exist_ok=True)
        write(receipts / "interruptions" / f"{name}.{uuid4().hex}.json", prior, exclusive=True)
    write(started, {"name": name, "lock_id": lock_id, "started_utc": stamp()})
    run = _ENGINE.run(model, tier, stress)
    nav, rows = run["equity"], run["trades"]
    if not nav.index.equals(_ENGINE.index) or abs(nav.iat[0] - 1000) > 1e-8:
        raise ValueError("Unexpected NAV clock or account reset: " + name)
    for t in rows:
        if not np.isclose(
            t["net"], t["gross"] + t["funding"] - t["fees"] - t["slippage"], atol=1e-7, rtol=1e-9
        ):
            raise ValueError("Trade ledger does not reconcile: " + name)
    if not np.isclose(nav.iat[-1], 1000 + sum(t["net"] for t in rows), atol=1e-6, rtol=1e-9):
        raise ValueError("Terminal NAV does not reconcile: " + name)
    spans = {k: v for k, v in SEGMENTS.items() if v[1] <= _ENGINE.right}
    result = {
        "model": model.name,
        "tier": tier,
        "stress": stress_name(stress),
        "periods": {
            k: period_metrics(run, left, right, _ENGINE.regimes, detail=stress is None)
            for k, (left, right) in spans.items()
        },
    }
    d = run.get("diagnostics", {})
    if model.eligible:
        result["cap_verified"] = d.get("observed_leverage_cap_ok") is not None and bool(
            d["observed_leverage_cap_ok"]
        )
    if stress is None:
        if "audit_events" in run:
            for label, (left, right) in spans.items():
                result["periods"][label]["funding_audit"] = dict(
                    Counter(
                        event["reason"]
                        for event in run["audit_events"]
                        if left.timestamp() <= event["time"] < right.timestamp()
                    )
                )
        result["diagnostics"] = {
            k: v
            for k, v in d.items()
            if isinstance(v, (float, int, bool, str, np.number)) or v is None
        }
        if model.kind == "C" and d.get("joint_throttle_verified") is not True:
            raise RuntimeError("Combined risk controller not verified")
        if "Fresh" in spans:
            result["fresh_pre_prior_research"] = period_metrics(
                run, FRESH, PRIOR, _ENGINE.regimes, detail=False
            )
            result["fresh_folds"] = rolling_oos(run, FRESH, SEALED)
        navfile = folder / "ledger" / f"{name}.feather"
        navfile.parent.mkdir(parents=True, exist_ok=True)
        nav.rename("equity").rename_axis("date").reset_index().to_feather(navfile)
        ledgerfile = folder / "ledger" / f"{name}.json"
        write(ledgerfile, rows)
        result["artifacts"] = {p.name: filehash(p) for p in (navfile, ledgerfile)}
    write(
        path,
        {
            "name": name,
            "lock_id": lock_id,
            "result": result,
            "sha256": digest(result),
            "completed_utc": stamp(),
        },
    )
    return name


def archive_reference():
    if not LEGACY.exists():
        return {"available": False}
    raw = read(LEGACY)
    if (
        raw.get("status") != "COMPLETE"
        or pd.Timestamp(raw["oos_from"]) != SEALED
        or pd.Timestamp(raw["oos_until"]) != END
    ):
        raise ValueError("Mismatched v1.21 reference")
    vals = {}
    for name in ("reversal_1h_0.0075", "reversal_1h_0.0100"):
        vals[name] = {
            tier: {k: v for k, v in row.items() if isinstance(v, (float, int)) or v is None}
            for tier, row in raw["candidates"][name]["tiers"].items()
        }
    return {"available": True, "path": str(LEGACY), "sha256": filehash(LEGACY), "values": vals}


def pack(folder, lock_id, final, expected):  # noqa: C901
    from scripts.swing_study.v122_report import render_report

    stats, ledger, curves = {}, {}, {t: {} for t in TIERS}
    all_models = list(models())
    for m, tier, stress in expected:
        name = keyfile(m, tier, stress)
        receipt = read(folder / "receipts" / f"{name}.json")
        data = receipt["result"]
        if receipt["lock_id"] != lock_id or digest(data) != receipt["sha256"]:
            raise ValueError("Invalid scenario receipt " + name)
        result = stats.setdefault(m.name, {"config": asdict(m), "centers": {}, "stress": {}})
        if m.eligible:
            result.setdefault("cap_verified", {})[name] = data["cap_verified"]
        for segment, val in data["periods"].items():
            if stress is None:
                result["centers"].setdefault(segment, {})[tier] = val
            else:
                result["stress"].setdefault(segment, {})[stress_name(stress)] = val
        if stress is not None:
            continue
        if tier == "mixed":
            result["mixed_extra"] = {
                k: data[k]
                for k in ("fresh_folds", "fresh_pre_prior_research", "diagnostics")
                if k in data
            }
        for fname, checksum in data["artifacts"].items():
            if filehash(folder / "ledger" / fname) != checksum:
                raise ValueError("Corrupt ledger " + fname)
        if m.eligible and m.kind != "C":
            curves[tier][m.name] = (
                pd.read_feather(folder / "ledger" / f"{name}.feather").set_index("date").equity
            )
        if tier == "mixed" and m in PORTFOLIO.values():
            chart_key = next(n for n, entry in PORTFOLIO.items() if entry == m)
            ledger[chart_key] = read(folder / "ledger" / f"{name}.json")
    contrasts = {}
    labels = tuple(stats[all_models[0].name]["centers"])
    for m in all_models:
        rec = stats[m.name]
        if final and m.eligible:
            rec["promotion"] = gate(
                m,
                rec["centers"],
                rec["stress"],
                metadata={"observed_cap_all_scenarios": all(rec["cap_verified"].values())},
            )
        if m.kind == "A":
            control = stats[Model("unfiltered", m.variant, m.size, False).name]
            contrasts[m.name] = {
                k: {
                    t: funding_contrast(control["centers"][k][t], rec["centers"][k][t])
                    for t in TIERS
                }
                for k in labels
            }
    out = {
        "status": "COMPLETE" if final else "PREVIEW_ONLY",
        "lock_id": lock_id,
        "scenario_count": len(expected),
        "models": stats,
        "funding_contrast": contrasts,
        "reference_v121": archive_reference() if final else {"available": False},
        "daily_correlations": {
            k: {t: first_cost_matrix(curves[t], *SEGMENTS[k]) for t in TIERS} for k in labels
        },
        "completed_utc": stamp(),
    }
    if final:
        out["promoted"] = [k for k, v in stats.items() if v.get("promotion", {}).get("passed")]
    write(folder / "summary.json", out)
    report_path = folder.parent / "v1_22_comparative_report.md" if final else folder / "preview.md"
    report_path.write_text(render_report(out), encoding="utf-8")
    if final:
        sidecar = {
            "status": "COMPLETE",
            "lock_id": lock_id,
            "completed_utc": out["completed_utc"],
            "scenario_count": len(expected),
            "report_sha256": filehash(report_path),
            "summary_sha256": filehash(folder / "summary.json"),
        }
        from freqtrade.rpc.study_receipt import emit_chart_receipt

        emit_chart_receipt(
            folder.parent / "v1_22_chart_receipt.json",
            lock_id=lock_id,
            start=int(START.timestamp()),
            end=int(END.timestamp()),
            ledgers=ledger,
        )
        sidecar["chart_sha256"] = filehash(folder.parent / "v1_22_chart_receipt.json")
        write(folder / "sealed_result.json", sidecar, exclusive=True)
    return out


def launch(folder, datadir, lock_id, phase, workers, resume):
    final = phase == "sealed"
    right = END if final else SEALED if phase == "preview" else FRESH
    if not final:
        folder = folder / f"{phase}_{lock_id[:12]}"
    folder.mkdir(parents=True, exist_ok=True)
    donefile = folder / "sealed_result.json"
    with exclusive_worker(folder):
        if final and donefile.exists():
            done = read(donefile)
            if done.get("lock_id") != lock_id or done.get("status") != "COMPLETE":
                raise ValueError("Invalid terminal receipt")
            recorded = {
                "report_sha256": folder.parent / "v1_22_comparative_report.md",
                "summary_sha256": folder / "summary.json",
                "chart_sha256": folder.parent / "v1_22_chart_receipt.json",
            }
            if any(not p.exists() or filehash(p) != done.get(k) for k, p in recorded.items()):
                raise ValueError(
                    "Previously completed report/export changed; will not reopen cohort"
                )
            print("SEALED_ALREADY_COMPLETE", lock_id, flush=True)
            return read(folder / "summary.json")
        if final:
            marker = folder / "sealed_opened.json"
            if marker.exists():
                if not resume or read(marker).get("lock_id") != lock_id:
                    raise ValueError(
                        "Seal already opened; --resume retains same locked cohort only"
                    )
            else:
                write(marker, {"lock_id": lock_id, "opened_utc": stamp()}, exclusive=True)
        wanted = [(m, t, s) for m in models() for t, s in scenarios(m) if final or s is None]
        jobs = [(m, t, s, folder, lock_id, resume) for m, t, s in wanted]
        if workers == 1:
            start_worker(datadir, right)
            for i, job in enumerate(jobs, 1):
                print(f"{i}/{len(jobs)}", caseworker(job), flush=True)
        else:
            with ProcessPoolExecutor(
                max_workers=workers, initializer=start_worker, initargs=(datadir, right)
            ) as pool:
                for i, name in enumerate(pool.map(caseworker, jobs, chunksize=1), 1):
                    print(f"{i}/{len(jobs)}", name, flush=True)
        if digest(protocol(datadir)) != lock_id:
            raise ValueError("Inputs changed in flight; refusing to certify results")
        return pack(folder, lock_id, final, wanted)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--phase", choices=("dev", "preview", "lock", "sealed", "all"), default="all")
    p.add_argument("--workers", type=int, default=1)
    p.add_argument("--datadir", type=Path, default=DATA)
    p.add_argument("--resume", action="store_true", help="Resume only the same locked cohort")
    args = p.parse_args(argv)
    if not 1 <= args.workers <= 6:
        p.error("--workers must be 1 through 6")
    data = args.datadir.resolve()
    # Fixed canonical output prevents opening the same dataset in arbitrary output
    # directories by accidentally changing a command-line path.
    folder = SESSION.resolve()
    snapshot = protocol(data)
    ident = digest(snapshot)
    print("PROTOCOL_ID", ident, flush=True)
    if args.phase in ("all", "dev", "preview"):
        # Preview is physically truncated before Sealed. It does not create the
        # canonical lock; reversible integration fixes are isolated by fingerprint.
        phase = "preview" if args.phase == "all" else args.phase
        location = folder / f"{phase}_{ident[:12]}" / "protocol.json"
        if not location.exists():
            write(location, {"lock_id": ident, "protocol": snapshot}, exclusive=True)
        if args.phase != "all" or not location.with_name("summary.json").exists():
            launch(folder, data, ident, phase, args.workers, args.resume)
        if args.phase != "all":
            return 0
    preview = folder / f"preview_{ident[:12]}" / "summary.json"
    evidence = read(preview) if preview.is_file() else {}
    if (
        evidence.get("status") != "PREVIEW_ONLY"
        or evidence.get("lock_id") != ident
        or evidence.get("scenario_count") != len(list(models())) * len(TIERS)
    ):
        raise ValueError("First validate the complete same-version Dev/Fresh preview")
    if args.phase == "sealed" and not (folder / "protocol_lock.json").is_file():
        raise ValueError("Run --phase lock before opening the sealed cohort")
    if setup_lock(folder, data)["lock_id"] != ident:
        raise ValueError("Changed inputs while locking")
    if args.phase != "lock":
        launch(folder, data, ident, "sealed", args.workers, args.resume)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
