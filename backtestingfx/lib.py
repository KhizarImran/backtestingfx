"""Helpers for ``backtestingfx.compat`` strategies, matching ``backtesting.lib``."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
import math
from numbers import Number
from typing import Any
import warnings

import numpy as np
import pandas as pd

from backtestingfx.compat import Backtest, Strategy, _parallel_map, _public_metrics, _summarize

__all__ = ("barssince", "cross", "crossover", "quantile", "compute_stats",
           "SignalStrategy", "TrailingStrategy", "FractionalBacktest", "MultiBacktest")


def barssince(condition: Sequence[bool], default: float = np.inf) -> float:
    """Count the bars since ``condition`` was last true, or return ``default`` if it never was."""
    return next((offset for offset, value in enumerate(reversed(np.asarray(condition))) if value),
                default)


def crossover(first: Any, second: Any) -> bool:
    """Return whether ``first`` just crossed above ``second`` on the last bar.

    Either argument may be a number: ``crossover(self.rsi, 30)``.
    """
    first = (first, first) if isinstance(first, Number) else np.asarray(first)
    second = (second, second) if isinstance(second, Number) else np.asarray(second)
    return len(first) >= 2 and len(second) >= 2 and first[-2] < second[-2] and first[-1] > second[-1]


def cross(first: Any, second: Any) -> bool:
    """Return whether the two series just crossed in either direction."""
    return crossover(first, second) or crossover(second, first)


def quantile(series: Sequence[float], quantile: float | None = None) -> float:
    """Return the value of ``series`` at ``quantile``, a number from 0 to 1.

    Without ``quantile``, return the fraction of earlier values that are below the last one.
    """
    values = np.asarray(series)
    if quantile is None:
        return np.mean(values[:-1] < values[-1]) if len(values) > 1 else np.nan
    if not 0 <= quantile <= 1:
        raise ValueError("quantile must be within [0, 1]")
    return np.nanquantile(values, quantile)


def compute_stats(*, stats: pd.Series, data: pd.DataFrame, trades: pd.DataFrame | None = None,
                  risk_free_rate: float = 0.0) -> pd.Series:
    """Recalculate the results of ``Backtest.run()``, optionally for some of its trades.

        longs = stats["_trades"][stats["_trades"]["Size"] > 0]
        long_stats = compute_stats(stats=stats, data=df, trades=longs, risk_free_rate=.02)

    ``data`` must be the same data the backtest used. ``risk_free_rate`` is an annual
    fraction, so 0.02 is 2%.
    """
    if not -1 < risk_free_rate < 1:
        raise ValueError("risk_free_rate must lie between -1 and 1")
    equity = stats["_equity_curve"]["Equity"].to_numpy()
    if len(data) != len(equity):
        raise ValueError("data must contain one row per equity observation")
    if trades is None:
        trades = stats["_trades"]
    else:
        # Reference subset reports mark each selected trade's PnL from entry onward.
        steps = np.zeros(len(equity))
        np.add.at(steps, trades["EntryBar"].to_numpy(dtype=np.intp), trades["PnL"])
        equity = equity[0] + steps.cumsum()
    return _summarize(equity, data.index, np.asarray(data["Close"], dtype=float), trades,
                      stats["_strategy"], risk_free_rate=risk_free_rate, show_commission=False)


class SignalStrategy(Strategy):
    """Strategy that trades from arrays instead of logic in ``next()``.

        class Signals(SignalStrategy):
            def init(self):
                super().init()
                self.set_signal(entry_size=signal * .95)

    Call ``super().init()``, and ``super().next()`` if you override ``next()``.
    """

    _entry_signal = (0,)
    _exit_signal = (0,)

    def set_signal(self, entry_size: Sequence[float], exit_portion: Sequence[float] | None = None,
                   *, plot: bool = True) -> None:
        """Set the orders to place on each bar. Call it in ``init()``.

        ``entry_size`` buys when positive and sells when negative, with the same meaning
        as ``size`` in ``buy()``. ``exit_portion`` closes that fraction of long trades when
        positive and of short trades when negative. Zero does nothing. Both need one value
        per bar.
        """
        def visible_signal(signal):
            values = np.asarray(signal, dtype=float)
            return np.where(values == 0, np.nan, values)

        self._entry_signal = self.I(visible_signal, entry_size, name="entry size",
                                    plot=plot, overlay=False, scatter=True)
        if exit_portion is not None:
            self._exit_signal = self.I(visible_signal, exit_portion, name="exit portion",
                                       plot=plot, overlay=False, scatter=True)

    def next(self) -> None:
        """Place this bar's orders. Call ``super().next()`` if you override it."""
        super().next()
        portion = self._exit_signal[-1]
        if portion > 0 or portion < 0:
            for trade in self.trades:
                if trade.is_long == (portion > 0):
                    trade.close(abs(portion))
        size = self._entry_signal[-1]
        if size > 0:
            self.buy(size=size)
        elif size < 0:
            self.sell(size=-size)


class TrailingStrategy(Strategy):
    """Strategy whose open trades get a stop loss that follows the price.

    The stop trails by a multiple of the average true range (ATR), 6 by default, and only
    moves in the trade's favor. Call ``super().init()`` and ``super().next()`` in your own
    methods.
    """

    _atr_multiple = 6.0

    def init(self) -> None:
        """Prepare the ATR. Call ``super().init()`` if you override it."""
        super().init()
        self.set_atr_periods()

    def set_atr_periods(self, periods: int = 100) -> None:
        """Set how many bars the average true range covers."""
        high, low, close = map(np.asarray, (self.data.High, self.data.Low, self.data.Close))
        previous_close = np.r_[np.nan, close[:-1]]
        true_range = np.maximum.reduce((high - low, abs(high - previous_close), abs(low - previous_close)))
        self._atr = pd.Series(true_range).rolling(periods).mean().bfill().to_numpy()

    def set_trailing_sl(self, n_atr: float = 6) -> None:
        """Set the stop distance as a multiple of the average true range."""
        self._atr_multiple = n_atr

    def set_trailing_pct(self, pct: float = .05) -> None:
        """Set the stop distance as a fraction of price: 0.05 is 5%.

        This is converted to an average multiple of ATR, so the distance is approximate.
        """
        if not 0 < pct < 1:
            raise ValueError("pct must be a rate between zero and one")
        self.set_trailing_sl(np.mean(np.asarray(self.data.Close) * pct / self._atr))

    def next(self) -> None:
        """Move the stops. Call ``super().next()`` if you override it."""
        super().next()
        distance = self._atr[len(self.data) - 1] * self._atr_multiple
        if not math.isfinite(distance):
            return
        close = self.data.Close[-1]
        for trade in self.trades:
            existing = trade.sl
            limit = close - distance if trade.is_long else close + distance
            if limit > 0 and (existing is None or (limit > existing if trade.is_long else limit < existing)):
                trade.sl = limit


class FractionalBacktest(Backtest):
    """``Backtest`` for assets traded in fractions, such as 0.01 BTC.

    Order sizes count multiples of ``fractional_unit``: with ``fractional_unit=.01``,
    ``buy(size=5)`` buys 0.05. Sizes and prices in the trade table are converted back.
    Inside the strategy, ``self.data`` prices are multiplied by ``fractional_unit``.
    """

    def __init__(self, data: pd.DataFrame, strategy: type[Strategy], *,
                 fractional_unit: float = 1e-8, **kwargs: Any):
        if "satoshi" in kwargs:
            warnings.warn("Use fractional_unit instead of satoshi.", DeprecationWarning, stacklevel=2)
            fractional_unit = 1 / kwargs.pop("satoshi")
        if not math.isfinite(fractional_unit) or fractional_unit <= 0:
            raise ValueError("fractional_unit must be finite and positive")
        self._fractional_unit = fractional_unit
        scaled = data.copy(deep=False)
        prices = ["Open", "High", "Low", "Close"]
        scaled[prices] = data[prices] * fractional_unit
        if "Volume" in scaled:
            scaled["Volume"] = data["Volume"] / fractional_unit
        super().__init__(scaled, strategy, **kwargs)

    def run(self, **kwargs: Any) -> pd.Series:
        """Run the strategy once. See ``Backtest.run()``."""
        result = super().run(**kwargs)
        trades = result["_trades"]
        trades["Size"] = trades["Size"] * self._fractional_unit
        prices = ["EntryPrice", "ExitPrice", "TP", "SL"]
        trades[prices] = trades[prices] / self._fractional_unit
        indicators = result["_strategy"]._indicators
        indicators[:] = [value / self._fractional_unit if value.overlay else value for value in indicators]
        return result


class MultiBacktest:
    """Run one strategy over several datasets.

        results = MultiBacktest([eurusd, gbpusd], SmaCross, cash=10_000).run(fast=5)

    Keyword arguments are passed to each ``Backtest``. Results have one column per dataset,
    numbered from 0.
    """

    def __init__(self, df_list: Iterable[pd.DataFrame], strategy_cls: type[Strategy], **kwargs: Any):
        self._backtests = [Backtest(data, strategy_cls, **kwargs) for data in df_list]

    def run(self, **kwargs: Any) -> pd.DataFrame:
        """Run every dataset with these strategy parameters and return their results."""
        return pd.DataFrame(dict(enumerate(_parallel_map(
            lambda backtest: _public_metrics(backtest.run(**kwargs)), self._backtests,
        ))))

    def optimize(self, **kwargs: Any) -> pd.DataFrame:
        """Optimize every dataset and return their scores by parameters. See ``Backtest.optimize()``."""
        return pd.DataFrame({
            number: backtest.optimize(return_heatmap=True, **kwargs)[1]
            for number, backtest in enumerate(self._backtests)
        })
