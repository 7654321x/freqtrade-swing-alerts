"""Keep the loss interface usable without importing the optional Optuna engine."""

from typing import TYPE_CHECKING

from freqtrade.optimize.hyperopt_loss.hyperopt_loss_interface import IHyperOptLoss


if TYPE_CHECKING:
    from freqtrade.optimize.hyperopt.hyperopt import Hyperopt


__all__ = ["Hyperopt", "IHyperOptLoss"]


def __getattr__(name: str):
    if name == "Hyperopt":
        from freqtrade.optimize.hyperopt.hyperopt import Hyperopt

        return Hyperopt
    raise AttributeError(name)
