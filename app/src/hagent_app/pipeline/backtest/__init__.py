"""Backtests, trials and invocation records (design sections 10.1, 10.7).

See ``app/README.md`` (section "Backtests and trials").
"""

from hagent_app.pipeline.backtest.component import BacktestComponent
from hagent_app.pipeline.backtest.config import BacktestConfig
from hagent_app.pipeline.backtest.runner import (
    Backtester,
    BacktestError,
    BacktestOptions,
)

__all__ = [
    "BacktestComponent",
    "BacktestConfig",
    "BacktestError",
    "BacktestOptions",
    "Backtester",
]
