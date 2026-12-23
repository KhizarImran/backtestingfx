"""Strategy helpers for the backtesting.py-compatible API."""

import math
from numbers import Number
import warnings

import numpy as np
import pandas as pd

from backtestingfx.compat import Backtest, Strategy, _parallel_map, _public_metrics, _summarize

__all__ = ("barssince", "cross", "crossover", "quantile", "compute_stats",
           "SignalStrategy", "TrailingStrategy", "FractionalBacktest", "MultiBacktest")


def barssince(condition, default=np.inf):
    """Count bars since the last true value."""
    return next((offset for offset, value in enumerate(reversed(np.asarray(condition))) if value),
                default)


def crossover(first, second):
    """Return whether the first series just crossed strictly above the second."""
    first = (first, first) if isinstance(first, Number) else np.asarray(first)
    second = (second, second) if isinstance(second, Number) else np.asarray(second)
    return len(first) >= 2 and len(second) >= 2 and first[-2] < second[-2] and first[-1] > second[-1]


def cross(first, second):
    return crossover(first, second) or crossover(second, first)


def quantile(series, quantile=None):
    values = np.asarray(series)
    if quantile is None:
        return np.mean(values[:-1] < values[-1]) if len(values) > 1 else np.nan
    if not 0 <= quantile <= 1:
        raise ValueError("quantile must be within [0, 1]")
    return np.nanquantile(values, quantile)


def compute_stats(*, stats, data, trades=None, risk_free_rate=0.0):
    """Recompute metrics, optionally from a subset of the closed trades."""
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
    """Submit orders from signed size and exit-portion arrays."""

    _entry_signal = (0,)
    _exit_signal = (0,)

    def set_signal(self, entry_size, exit_portion=None, *, plot=True):
        def visible_signal(signal):
            values = np.asarray(signal, dtype=float)
            return np.where(values == 0, np.nan, values)

        self._entry_signal = self.I(visible_signal, entry_size, name="entry size",
                                    plot=plot, overlay=False, scatter=True)
        if exit_portion is not None:
            self._exit_signal = self.I(visible_signal, exit_portion, name="exit portion",
                                       plot=plot, overlay=False, scatter=True)

    def next(self):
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
    """Trail each open trade's stop by a multiple of average true range."""

    _atr_multiple = 6.0

    def init(self):
        super().init()
        self.set_atr_periods()

    def set_atr_periods(self, periods=100):
        high, low, close = map(np.asarray, (self.data.High, self.data.Low, self.data.Close))
        previous_close = np.r_[np.nan, close[:-1]]
        true_range = np.maximum.reduce((high - low, abs(high - previous_close), abs(low - previous_close)))
        self._atr = pd.Series(true_range).rolling(periods).mean().bfill().to_numpy()

    def set_trailing_sl(self, n_atr=6):
        self._atr_multiple = n_atr

    def set_trailing_pct(self, pct=.05):
        if not 0 < pct < 1:
            raise ValueError("pct must be a rate between zero and one")
        self.set_trailing_sl(np.mean(np.asarray(self.data.Close) * pct / self._atr))

    def next(self):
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
    """Trade integer multiples of a fractional asset unit."""

    def __init__(self, data, strategy, *, fractional_unit=1e-8, **kwargs):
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

    def run(self, **kwargs):
        result = super().run(**kwargs)
        trades = result["_trades"]
        trades["Size"] = trades["Size"] * self._fractional_unit
        prices = ["EntryPrice", "ExitPrice", "TP", "SL"]
        trades[prices] = trades[prices] / self._fractional_unit
        indicators = result["_strategy"]._indicators
        indicators[:] = [value / self._fractional_unit if value.overlay else value for value in indicators]
        return result


class MultiBacktest:
    """Run independent backtests and align their metrics or heatmaps by dataset."""

    def __init__(self, df_list, strategy_cls, **kwargs):
        self._backtests = [Backtest(data, strategy_cls, **kwargs) for data in df_list]

    def run(self, **kwargs):
        return pd.DataFrame(dict(enumerate(_parallel_map(
            lambda backtest: _public_metrics(backtest.run(**kwargs)), self._backtests,
        ))))

    def optimize(self, **kwargs):
        return pd.DataFrame({
            number: backtest.optimize(return_heatmap=True, **kwargs)[1]
            for number, backtest in enumerate(self._backtests)
        })
