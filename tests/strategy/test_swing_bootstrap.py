import argparse
import io
import os
import sys
from contextlib import redirect_stderr, redirect_stdout
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import pandas as pd

from freqtrade.configuration.config_validation import validate_config_consistency
from freqtrade.configuration.load_config import load_from_files
from freqtrade.enums import RunMode
from freqtrade.resolvers import StrategyResolver
from scripts import download_swing_data as downloader
from scripts.init_swing_paper import BASE, DATA, PAPER, initialize
from scripts.swing_study.inputs import FRAMES, PAIRS, contract, positive


class BootstrapTests(TestCase):
    def test_resolve_paper_config_and_strategy_without_exchange(self):
        with TemporaryDirectory() as directory:
            dest = Path(directory)
            initialize(dest)
            for path in (dest / PAPER, downloader.TEMPLATE):
                config = load_from_files([str(path)])
                config.update(runmode=RunMode.DRY_RUN, user_data_dir=DATA)
                strategy = StrategyResolver.load_strategy(config)
                validate_config_consistency(config)
                strategy.bot_start()
                self.assertTrue(config["dry_run"])
                self.assertEqual(config["initial_state"], "running")
                self.assertFalse(config["swing_atr_sizing"])
                self.assertEqual(config["strategy"], "Swing4hPaper")
                self.assertEqual(
                    (config["timeframe"], config["trading_mode"], config["margin_mode"]),
                    ("4h", "futures", "isolated"),
                )
                self.assertEqual(
                    strategy.leverage(PAIRS[0], datetime.now(UTC), 10, 5, 10, None, "short"), 1.0
                )
                self.assertEqual(
                    (config["dry_run_wallet"], config["stake_amount"], config["max_open_trades"]),
                    (1000, 150, 2),
                )
                exchange = config["exchange"]
                self.assertEqual(exchange["pair_whitelist"], list(PAIRS))
                self.assertEqual((exchange["key"], exchange["secret"]), ("", ""))
                api = config["api_server"]
                self.assertEqual(api["listen_ip_address"], "127.0.0.1")
                self.assertEqual(api["enabled"], path == dest / PAPER)
                if api["enabled"]:
                    self.assertGreaterEqual(len(api["password"]), 24)
                    self.assertNotEqual(api["password"], api["jwt_secret_key"])
                    self.assertEqual(config["add_config_files"], [BASE])

    def test_optional_backend_aliases_are_resolved_on_demand(self):
        from freqtrade.freqai import tensorboard
        from freqtrade.optimize import hyperopt, space

        dims = SimpleNamespace(
            DimensionProtocol=object(),
            ft_CategoricalDistribution=object(),
            ft_IntDistribution=object(),
            ft_FloatDistribution=object(),
        )
        tb = SimpleNamespace(TensorboardLogger=object(), TensorBoardCallback=object())
        base = SimpleNamespace(BaseTensorboardLogger=object(), BaseTensorBoardCallback=object())
        backend = SimpleNamespace(Hyperopt=object())
        light = SimpleNamespace(LightGBMTensorboardCallback=object())
        modules = {
            "freqtrade.optimize.hyperopt.hyperopt": backend,
            "freqtrade.optimize.space.decimalspace": SimpleNamespace(SKDecimal=object()),
            "freqtrade.freqai.tensorboard.tensorboard": tb,
            "freqtrade.freqai.tensorboard.lightgbm_callback": light,
            "freqtrade.freqai.tensorboard.base_tensorboard": base,
        }
        with (
            patch.dict(sys.modules, modules),
            patch.object(space, "optunaspaces", dims, create=True),
        ):
            self.assertIs(hyperopt.Hyperopt, backend.Hyperopt)
            self.assertIs(space.Categorical, dims.ft_CategoricalDistribution)
            self.assertIs(space.Dimension, dims.DimensionProtocol)
            self.assertIs(space.Real, dims.ft_FloatDistribution)
            self.assertIs(space.Integer, dims.ft_IntDistribution)
            self.assertIs(
                space.SKDecimal, modules["freqtrade.optimize.space.decimalspace"].SKDecimal
            )
            self.assertIs(tensorboard.TBLogger, tb.TensorboardLogger)
            self.assertIs(tensorboard.TBCallback, tb.TensorBoardCallback)
            self.assertIs(tensorboard.LightGBMCallback, light.LightGBMTensorboardCallback)
            sys.modules["freqtrade.freqai.tensorboard.lightgbm_callback"] = None
            self.assertIs(tensorboard.TBLogger, base.BaseTensorboardLogger)
            self.assertIs(tensorboard.TBCallback, base.BaseTensorBoardCallback)
            self.assertIsNone(tensorboard.LightGBMCallback)

    def test_does_not_overwrite_either_existing_file(self):
        for name in (PAPER, BASE):
            with TemporaryDirectory() as directory:
                dest = Path(directory)
                (dest / name).write_text("keep", encoding="utf-8")
                with self.assertRaises(FileExistsError):
                    initialize(dest)
                self.assertEqual(list(dest.iterdir()), [dest / name])
                self.assertEqual((dest / name).read_text(encoding="utf-8"), "keep")

    def test_contract_and_day_arguments(self):
        for value in ("btC", "BTCUSDT", PAIRS[0]):
            self.assertEqual(contract(value), PAIRS[0])
        for value in ("BTC/USD", "BTC/USDT", ".*", "--erase", "USDT"):
            with self.assertRaises(argparse.ArgumentTypeError):
                contract(value)
        with self.assertRaises(argparse.ArgumentTypeError):
            positive("0")

    @patch.object(downloader.subprocess, "run")
    def test_public_command_preview_failure_and_missing_files(self, run):
        with (
            TemporaryDirectory() as directory,
            redirect_stdout(io.StringIO()),
            redirect_stderr(io.StringIO()),
            patch.dict(os.environ, {"FREQTRADE__DRY_RUN": "false"}),
        ):
            args = ["--datadir", directory]
            self.assertEqual(downloader.main(args + ["--preview"]), 0)
            run.assert_not_called()
            run.return_value.returncode = 7
            self.assertEqual(downloader.main(args), 7)
            cmd = run.call_args.args[0]
            self.assertEqual(cmd[1:4], ["-m", "freqtrade", "download-data"])
            self.assertIn(str(downloader.TEMPLATE), cmd)
            self.assertNotIn("FREQTRADE__DRY_RUN", run.call_args.kwargs["env"])
            self.assertNotIn("--prepend", cmd)
            self.assertTrue(set(PAIRS + FRAMES).issubset(cmd))
            start, end = [datetime.strptime(d, "%Y%m%d") for d in cmd[-1].split("-")]
            self.assertEqual(end - start, timedelta(days=365))
            run.return_value.returncode = 0
            self.assertEqual(downloader.main(args), 1)

    def test_interior_gap_is_not_mistaken_for_a_successful_download(self):
        start = datetime(2025, 1, 1, tzinfo=UTC)
        end = start + timedelta(days=1)
        with TemporaryDirectory() as folder:
            dest = Path(folder)
            (dest / "futures").mkdir()
            path = dest / "futures/BTC_USDT_USDT-5m-futures.feather"
            dates = pd.date_range(start, end, freq="5min", inclusive="left").as_unit("ms")
            for data, expected in [(dates, start), (dates.delete(5), None)]:
                pd.DataFrame({"date": data}).to_feather(path)
                name, first, _ = next(downloader.coverage(dest, PAIRS, requested=(start, end)))
                self.assertEqual(name, path.name)
                self.assertEqual(first, expected)

    @patch.object(downloader.subprocess, "run")
    def test_backfill_then_append(self, run):
        now = datetime.now(UTC)
        run.return_value.returncode = 0
        before = [("sample", now - timedelta(days=1), now)]
        after = [("sample", now - timedelta(days=12), now)]
        with (
            patch.object(downloader, "coverage", side_effect=[before, after]),
            redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(downloader.main(["--pairs", "SOLUSDT", "--days", "10"]), 0)
        first, last = [call.args[0] for call in run.call_args_list]
        self.assertIn("SOL/USDT:USDT", first)
        self.assertEqual(first, [*last, "--prepend"])
