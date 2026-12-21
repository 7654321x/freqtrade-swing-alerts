"""Resolve Optuna-backed dimensions only when a strategy actually requests them."""

from typing import TYPE_CHECKING


if TYPE_CHECKING:
    from .decimalspace import SKDecimal
    from .optunaspaces import (
        DimensionProtocol,
        ft_CategoricalDistribution,
        ft_FloatDistribution,
        ft_IntDistribution,
    )

    Dimension = DimensionProtocol
    Categorical = ft_CategoricalDistribution
    Integer = ft_IntDistribution
    Real = ft_FloatDistribution


__all__ = ["Categorical", "Dimension", "Integer", "Real", "SKDecimal"]
_ALIASES = {
    "Dimension": "DimensionProtocol",
    "Categorical": "ft_CategoricalDistribution",
    "Integer": "ft_IntDistribution",
    "Real": "ft_FloatDistribution",
}


def __getattr__(name: str):
    if name == "SKDecimal":
        from .decimalspace import SKDecimal

        return SKDecimal
    if name in _ALIASES or name in _ALIASES.values():
        from . import optunaspaces

        return getattr(optunaspaces, _ALIASES.get(name, name))
    raise AttributeError(name)
