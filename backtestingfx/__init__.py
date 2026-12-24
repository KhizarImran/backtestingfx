"""Backtest trading strategies on a Rust engine.

There are two ways to write a strategy:

- ``backtestingfx`` is for FX. Orders are sized in lots and by default fill at the current
  bar's close. Subclass ``Strategy`` and call ``Backtest(df, MyStrategy).run()``.
- ``backtestingfx.compat`` runs backtesting.py strategies. Orders are sized in units, or a
  fraction of buying power, and fill on the next bar. Its helpers are in ``backtestingfx.lib``.

Their ``Strategy`` and ``Backtest`` classes are not interchangeable.
"""

from backtestingfx._backtestingfx import (
    Bar, Broker, Engine, Liquidation, MarginConfig, OrderRejection, OrderResult, Position, Stats,
    SwapCharge, SwapConfig, Trade,
)
from backtestingfx.backtest import Backtest, Strategy

__all__ = [
    "Backtest", "Strategy", "Stats", "Trade", "Position", "Bar", "OrderResult", "OrderRejection",
    "MarginConfig", "Liquidation", "SwapConfig", "SwapCharge", "Broker", "Engine",
]
