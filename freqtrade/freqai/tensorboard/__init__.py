"""Defer optional ML backends until a callback or logger is requested."""

__all__ = ("TBLogger", "TBCallback", "LightGBMCallback")


def __getattr__(name: str):
    if name not in __all__:
        raise AttributeError(name)
    try:
        from freqtrade.freqai.tensorboard.lightgbm_callback import LightGBMTensorboardCallback
        from freqtrade.freqai.tensorboard.tensorboard import TensorBoardCallback, TensorboardLogger

        return {
            "TBLogger": TensorboardLogger,
            "TBCallback": TensorBoardCallback,
            "LightGBMCallback": LightGBMTensorboardCallback,
        }[name]
    except ModuleNotFoundError:
        # Keep the non-Torch FreqAI fallback.
        from freqtrade.freqai.tensorboard.base_tensorboard import (
            BaseTensorBoardCallback,
            BaseTensorboardLogger,
        )

        return {
            "TBLogger": BaseTensorboardLogger,
            "TBCallback": BaseTensorBoardCallback,
            "LightGBMCallback": None,
        }[name]
