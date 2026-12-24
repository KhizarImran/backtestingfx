"""Run backtesting.py 0.6.6 strategies on the Rust engine.

Change ``from backtesting import Backtest, Strategy`` to
``from backtestingfx.compat import Backtest, Strategy`` and keep the strategy as it is.
Helpers such as ``crossover`` are in ``backtestingfx.lib``.

Here ``size`` is in units, or a fraction of buying power below 1, and orders fill on the
next bar. The top-level ``backtestingfx`` API uses lots and fills immediately by default.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
import itertools
import math
import multiprocessing
import os
import sys
import warnings
from dataclasses import dataclass, field
from functools import lru_cache
from numbers import Number
from typing import Any
from weakref import WeakValueDictionary

import numpy as np
import pandas as pd

from backtestingfx.backtest import Backtest as _FxBacktest
from backtestingfx.backtest import Strategy as _FxStrategy
from backtestingfx.backtest import _Adapter, _ReferenceDataView, _StrategyColumn


__all__ = ("Backtest", "Strategy", "Order", "Position", "Trade")

_FULL_EQUITY = 1.0 - sys.float_info.epsilon


_worker_task = None


def _start_worker(function, items):
    global _worker_task
    _worker_task = function, items


def _call_worker(index):
    function, items = _worker_task
    return function(items[index])


def _parallel_map(function, items):
    """Map in order over forked workers, since Python callbacks hold the GIL.

    Fork passes the function and items to workers without pickling, and tasks are sent as
    indexes, so locally defined strategies work. Other platforms, and daemonic callers,
    run sequentially.
    """
    workers = 1
    if sys.platform.startswith("linux") and not multiprocessing.current_process().daemon:
        workers = min(len(os.sched_getaffinity(0)), len(items))
    if workers < 2:
        return [function(item) for item in items]
    with multiprocessing.get_context("fork").Pool(workers, _start_worker, (function, items)) as pool:
        return pool.map(_call_worker, range(len(items)), chunksize=math.ceil(len(items) / (workers * 4)))


def _public_metrics(stats):
    return stats.filter(regex="^[^_]")


def _indicator_label(value):
    if isinstance(value, (Number, str)):
        return str(value)
    if isinstance(value, pd.DataFrame):
        return "df"
    if callable(value):
        name = getattr(value, "__name__", type(value).__name__).replace("<lambda>", "λ")
    else:
        name = str(getattr(value, "name", "") or "")
    if name in ("Open", "High", "Low", "Close", "Volume"):
        return name[0]
    return name if len(name) <= 10 else name[:9] + "…"


def _elapsed(end, start):
    try:
        return end - start
    except TypeError:
        # Reference input also permits nonnumeric labels; they have no duration.
        return np.full(len(end), np.nan)


def _trade_table(stats, strategy):
    # Read native offsets directly to avoid wrapping each row's positional fields.
    records = stats._native.trades
    columns = ("Size", "EntryBar", "ExitBar", "EntryPrice", "ExitPrice", "SL", "TP",
               "PnL", "Commission", "ReturnPct", "EntryTime", "ExitTime", "Duration", "Tag")
    if not records:
        return pd.DataFrame(columns=columns, dtype=float)

    entry_bars = np.array([trade.entry_timestamp for trade in records], dtype=np.intp)
    exit_bars = np.array([trade.exit_timestamp for trade in records], dtype=np.intp)
    entry_time, exit_time = stats.index.take(entry_bars), stats.index.take(exit_bars)
    sizes = np.array([int(trade.lot_size) * (1 if trade.is_long else -1) for trade in records])
    entry_price = np.array([trade.entry_price for trade in records])
    exit_price = np.array([trade.exit_price for trade in records])
    commissions = np.array([trade.commission for trade in records])
    with np.errstate(divide="ignore", invalid="ignore"):
        returns = np.sign(sizes) * (exit_price / entry_price - 1) - commissions / (abs(sizes) * entry_price)
    trades = pd.DataFrame({
        "Size": sizes, "EntryBar": entry_bars, "ExitBar": exit_bars,
        "EntryPrice": entry_price, "ExitPrice": exit_price,
        "SL": [trade.stop_loss for trade in records], "TP": [trade.take_profit for trade in records],
        "PnL": [trade.pnl for trade in records], "Commission": commissions, "ReturnPct": returns,
        "EntryTime": entry_time, "ExitTime": exit_time,
        "Duration": _elapsed(exit_time, entry_time),
        "Tag": [strategy._order_tags.get(trade.entry_order_id) for trade in records],
    })
    for indicator in strategy._indicators:
        series = np.atleast_2d(np.asarray(indicator))
        for number, values in enumerate(series):
            suffix = f"_{number}" if len(series) > 1 else ""
            trades[f"Entry_{indicator.name}{suffix}"] = values[entry_bars]
            trades[f"Exit_{indicator.name}{suffix}"] = values[exit_bars]
    return trades


def _equity_table(equity, index):
    with np.errstate(divide="ignore", invalid="ignore"):
        drawdown = 1 - equity / np.maximum.accumulate(equity)
    resets = np.union1d(np.flatnonzero(drawdown == 0), [len(index) - 1])
    episodes = np.diff(resets) > 1
    start, end = resets[:-1][episodes], resets[1:][episodes]
    if len(end):
        elapsed = _elapsed(index.take(end), index.take(start))
        durations = pd.Series(elapsed, index=end).reindex(range(len(index))).array
        average_peak = np.mean([np.max(drawdown[first:last + 1]) for first, last in zip(start, end)])
    else:
        # With no completed drawdown interval, 0.6.6 reports any terminal
        # one-bar drawdown directly in both the duration and peak series.
        durations = np.where(drawdown == 0, np.nan, drawdown)
        average_peak = np.mean(durations[~np.isnan(durations)]) if np.any(~np.isnan(durations)) else np.nan
    table = pd.DataFrame({"Equity": equity, "DrawdownPct": drawdown,
                          "DrawdownDuration": durations}, index=index)
    return table, average_peak


def _geometric_return(returns):
    growth = 1 + np.where(np.isnan(returns), 0.0, returns)
    if not len(growth):
        return np.nan
    if np.any(growth <= 0):
        return 0.0
    return np.expm1(np.log(growth).mean())


def _annualized_returns(equity, period, duration):
    index = equity.index
    if not isinstance(index, pd.DatetimeIndex):
        return {"Return (Ann.) [%]": 0.0, "Volatility (Ann.) [%]": np.nan}, np.nan

    calendar = {
        7: (52, pd.offsets.Week(weekday=6)),
        31: (12, pd.offsets.MonthEnd()),
        365: (1, pd.offsets.YearEnd()),
    }
    weekdays = index.day_of_week
    trading_days = 365 if np.mean(weekdays >= 5) > .6 * 2 / 7 else 252
    periods, frequency = calendar.get(period.days, (trading_days, pd.offsets.Day()))
    returns = equity.resample(frequency).last().dropna().pct_change().dropna()
    growth = 1 + _geometric_return(returns.to_numpy())
    with np.errstate(over="ignore", invalid="ignore"):
        annual_growth = np.power(growth, periods)
        volatility = np.sqrt(np.power(returns.var() + growth**2, periods) - annual_growth**2)
    years = (duration.days + duration.seconds / 86400) / 365.25
    cagr = (equity.iloc[-1] / equity.iloc[0])**(1 / years) - 1 if years else np.nan
    downside = np.sqrt(periods * np.mean(returns.clip(upper=0).to_numpy() ** 2)) if len(returns) else np.nan
    return {
        "Return (Ann.) [%]": (annual_growth - 1) * 100,
        "Volatility (Ann.) [%]": volatility * 100,
        "CAGR [%]": cagr * 100,
    }, downside


def _results(stats, strategy):
    trades = _trade_table(stats, strategy)
    return _summarize(np.asarray(stats.equity_curve[1:]), stats.index,
                      np.asarray(strategy.data.Close, dtype=float), trades, strategy)


def _summarize(marks, index, close, trades, strategy, *, risk_free_rate=0.0, show_commission=True):
    equity_table, average_drawdown = _equity_table(marks, index)
    equity = equity_table["Equity"]
    pnl, returns = trades["PnL"], trades["ReturnPct"]
    win_rate = (pnl > 0).mean()
    deviation = pnl.std()
    sqn = math.sqrt(len(pnl)) * pnl.mean() / deviation if deviation > 0 else np.nan
    duration = _elapsed(index[-1:], index[:1])[0]
    commission = trades["Commission"].sum()
    try:
        period = pd.Series(index[-100:]).diff().median()
    except TypeError:
        period = np.nan

    def round_duration(value):
        if isinstance(value, pd.Timedelta) and isinstance(period, pd.Timedelta):
            resolution = getattr(period, "resolution_string", None) or period.resolution
            return value.ceil(resolution)
        return value

    # Difference of interval starts/ends counts bars covered by any closed trade.
    coverage = np.zeros(len(index) + 1, dtype=np.intp)
    np.add.at(coverage, trades["EntryBar"].to_numpy(dtype=np.intp), 1)
    np.add.at(coverage, trades["ExitBar"].to_numpy(dtype=np.intp) + 1, -1)
    exposure = np.mean(coverage[:-1].cumsum() > 0)
    annual, downside = _annualized_returns(equity, period, duration)
    start_price = close[strategy._warmup]
    drawdown = equity_table["DrawdownPct"].max()
    drawdown_durations = equity_table["DrawdownDuration"]
    with np.errstate(divide="ignore", invalid="ignore"):
        buy_hold = (close[-1] - start_price) / start_price * 100
        total_return = (marks[-1] - marks[0]) / marks[0] * 100
        beta = np.nan
        if len(marks) > 2:
            covariance = np.cov(np.log(marks[1:] / marks[:-1]), np.log(close[1:] / close[:-1]))
            beta = covariance[0, 1] / covariance[1, 1]
        annual_return = annual["Return (Ann.) [%]"]
        sortino = np.divide(annual_return / 100 - risk_free_rate, downside)
        payoff = pnl[pnl > 0].mean() / -pnl[pnl < 0].mean()
        kelly = win_rate - (1 - win_rate) / payoff
    return pd.Series({
        "Start": index[0], "End": index[-1], "Duration": duration,
        "Exposure Time [%]": exposure * 100,
        "Equity Final [$]": marks[-1], "Equity Peak [$]": equity.max(),
        **({"Commissions [$]": commission} if show_commission and commission else {}),
        "Return [%]": total_return, "Buy & Hold Return [%]": buy_hold,
        **annual,
        "Sharpe Ratio": (annual_return - risk_free_rate * 100) / (annual["Volatility (Ann.) [%]"] or np.nan),
        "Sortino Ratio": sortino,
        "Calmar Ratio": annual_return / (100 * drawdown or np.nan),
        "Alpha [%]": total_return - beta * buy_hold - (1 - beta) * risk_free_rate * 100, "Beta": beta,
        "Max. Drawdown [%]": -100 * drawdown, "Avg. Drawdown [%]": -100 * average_drawdown,
        "Max. Drawdown Duration": round_duration(drawdown_durations.max()),
        "Avg. Drawdown Duration": round_duration(drawdown_durations.mean()),
        "# Trades": len(trades), "Win Rate [%]": win_rate * 100,
        "Best Trade [%]": returns.max() * 100, "Worst Trade [%]": returns.min() * 100,
        "Avg. Trade [%]": _geometric_return(returns.to_numpy()) * 100,
        "Max. Trade Duration": round_duration(trades["Duration"].max()),
        "Avg. Trade Duration": round_duration(trades["Duration"].mean()),
        "Profit Factor": returns[returns > 0].sum() / (-returns[returns < 0].sum() or np.nan),
        "Expectancy [%]": returns.mean() * 100, "SQN": sqn, "Kelly Criterion": kelly,
        "_strategy": strategy, "_equity_curve": equity_table, "_trades": trades,
    }, dtype=object)


@dataclass(frozen=True, eq=False)
class Order:
    """An order waiting to fill, listed in ``Strategy.orders``.

    ``buy()`` and ``sell()`` return entry orders. Stops, targets and queued closes
    also appear here, with ``parent_trade`` set to the trade they would close.

    Attributes:
        size: Units, or a fraction of buying power below 1. Negative for sells.
        limit: Limit price, or None.
        sl: Stop-loss price for the trade this order opens, or None.
        tp: Take-profit price for the trade this order opens, or None.
        tag: The value passed as ``tag`` when the order was placed.
        parent_trade: The trade this order closes, or None for an entry.
    """

    size: float
    limit: float | None = None
    sl: float | None = None
    tp: float | None = None
    tag: Any = None
    _stop: float = field(default=None, repr=False)
    _broker: object = field(default=None, repr=False)
    _id: int = field(default=None, repr=False)
    parent_trade: Trade | None = field(default=None, repr=False)
    _contingent: bool = field(default=False, repr=False)

    @property
    def is_long(self) -> bool:
        """Whether this is a buy order."""
        return self.size > 0

    @property
    def is_short(self) -> bool:
        """Whether this is a sell order."""
        return self.size < 0

    @property
    def is_contingent(self) -> bool:
        """Whether this is the stop loss or take profit of an open trade."""
        if self._contingent:
            if self._broker._reference_order_is_live(self._id) or self.parent_trade.exit_bar is not None:
                return True
            object.__setattr__(self, "_contingent", False)
        return False

    @property
    def stop(self) -> float | None:
        """Stop price, or None if there is none or it has already been hit."""
        if self._broker is None or self.parent_trade is not None:
            return self._stop
        return self._broker._reference_order_stop(self._id)

    def cancel(self) -> None:
        """Cancel the order. Raises ``ValueError`` if it is no longer pending."""
        if self._broker is None or not self._broker._cancel_reference_order(self._id):
            raise ValueError("order is no longer pending")
        object.__setattr__(self, "_contingent", False)


class Trade:
    """An open or closed trade, from ``Strategy.trades`` or ``Strategy.closed_trades``.

    Assign to ``sl`` or ``tp`` to move the stop loss or take profit, or assign None
    to remove it.
    """

    def __init__(self, strategy, record, *, closed=False):
        self._strategy = strategy
        self._record = record
        self._closed = closed
        self._id = record.position_id if closed else record.id

    def _current(self):
        if self._closed:
            return self._record
        broker = self._strategy._broker
        record = broker._position_by_id(self._id)
        if record is not None:
            return record
        return broker._closed_trade_by_id(self._id) or self._record

    @property
    def size(self) -> int:
        """Units still held, or units closed for a closed trade. Negative when short."""
        return int(self._current().lot_size) * (1 if self.is_long else -1)

    @property
    def is_long(self) -> bool:
        """Whether the trade is long."""
        return self._record.is_long

    @property
    def is_short(self) -> bool:
        """Whether the trade is short."""
        return not self.is_long

    @property
    def entry_price(self) -> float:
        """Price at which the trade opened, including spread."""
        return self._record.entry_price

    @property
    def entry_bar(self) -> int:
        """Zero-based number of the bar on which the trade opened."""
        return self._record.entry_bar

    @property
    def entry_time(self) -> Any:
        """Index label of the bar on which the trade opened."""
        return self._record.entry_time

    @property
    def exit_bar(self) -> int | None:
        """Number of the bar on which the trade closed, or None while it is open."""
        return getattr(self._current(), "exit_timestamp", None) if not self._closed else self._record.exit_bar

    @property
    def exit_time(self) -> Any:
        """Index label of the bar on which the trade closed, or None while it is open."""
        bar = self.exit_bar
        return self._strategy._snapshot.label(bar) if bar is not None else None

    @property
    def exit_price(self) -> float | None:
        """Price at which the trade closed, or None while it is open."""
        return getattr(self._current(), "exit_price", None)

    @property
    def tag(self) -> Any:
        """The ``tag`` of the order that opened this trade."""
        return self._strategy._order_tags.get(self._record.entry_order_id)

    @property
    def pl(self) -> float:
        """Profit or loss in cash. Commission is included once the trade is closed."""
        record = self._current()
        pnl = getattr(record, "pnl", None)
        if pnl is not None:
            return pnl
        direction = 1 if self.is_long else -1
        return direction * record.lot_size * (self._strategy.data.Close[-1] - self.entry_price)

    @property
    def pl_pct(self) -> float:
        """Profit or loss as a fraction of the entry price: 0.05 means 5%.

        ``Position.pl_pct`` is a percentage instead, as in backtesting.py.
        """
        record = self._current()
        price = getattr(record, "exit_price", None)
        if price is None:
            price = self._strategy.data.Close[-1]
        gross = (1 if self.is_long else -1) * (price / self.entry_price - 1)
        return gross - getattr(record, "commission", 0.0) / (record.lot_size * self.entry_price)

    @property
    def value(self) -> float:
        """Absolute size times the current price, or the exit price once closed."""
        price = self.exit_price
        return abs(self.size) * (self._strategy.data.Close[-1] if price is None else price)

    @property
    def sl(self) -> float | None:
        """Stop-loss price, or None. Assign to move or remove it."""
        return self._current().stop_loss

    @sl.setter
    def sl(self, level: float | None) -> None:
        self._set_exit(True, level)

    @property
    def tp(self) -> float | None:
        """Take-profit price, or None. Assign to move or remove it."""
        return self._current().take_profit

    @tp.setter
    def tp(self, level: float | None) -> None:
        self._set_exit(False, level)

    def _set_exit(self, stop, level):
        if not self._closed:
            self._strategy._broker._set_reference_exit(self._id, stop, level)
            if self._strategy._orders:
                self._strategy._refresh_orders()

    def close(self, portion: float = 1.) -> None:
        """Queue an order to close this fraction of the trade, rounded to at least one unit."""
        if not 0 < portion <= 1:
            raise ValueError("portion must be between zero (exclusive) and one")
        if not self._closed:
            self._strategy.close_partial(self._id, max(1, round(abs(self.size) * portion)))


class Position:
    """All open trades combined, from ``Strategy.position``.

    It is truthy when the net size is not zero: ``if not self.position: self.buy()``.
    """

    def __init__(self, strategy):
        self._strategy = strategy

    def __bool__(self):
        return self.size != 0

    @property
    def size(self) -> int:
        """Net units held. Negative when short."""
        return int(self._strategy._broker._position_size)

    @property
    def is_long(self) -> bool:
        """Whether the net size is positive."""
        return self.size > 0

    @property
    def is_short(self) -> bool:
        """Whether the net size is negative."""
        return self.size < 0

    @property
    def pl(self) -> float:
        """Open profit or loss in cash at the current close, before exit commission."""
        return self._strategy._broker._position_pl(self._strategy._bar.close)

    @property
    def pl_pct(self) -> float:
        """Open profit or loss as a percentage of the amount invested: 5.0 means 5%."""
        invested = self._strategy._broker._position_invested
        return self.pl / invested * 100 if invested else 0.0

    def close(self, portion: float = 1.) -> None:
        """Queue orders to close this fraction of every open trade."""
        for trade in self._strategy.trades:
            trade.close(portion)


class Strategy(_FxStrategy):
    """Base class for backtesting.py-style strategies.

    Subclass it and implement ``init()`` and ``next()``. Declare parameters as class
    attributes so ``run()`` and ``optimize()`` can override them.

        class SmaCross(Strategy):
            fast = 10
            slow = 50

            def init(self):
                self.fast_sma = self.I(sma, self.data.Close, self.fast)
                self.slow_sma = self.I(sma, self.data.Close, self.slow)

            def next(self):
                if crossover(self.fast_sma, self.slow_sma):
                    self.buy(size=1000)
                elif crossover(self.slow_sma, self.fast_sma):
                    self.position.close()

    ``self.data.Close`` and the other columns are arrays. In ``init()`` they hold
    every bar; in ``next()`` they end at the current bar, so ``[-1]`` is the latest
    value. ``next()`` starts once every indicator has a value, and never on the first
    bar. Orders fill on the next bar.

    Orders are sized in units here. ``backtestingfx.Strategy`` uses lots instead.
    """

    def __init__(self, broker, data, params):
        super().__init__()
        self._broker = broker
        self._data_view = data
        self._params = params
        self._position = Position(self)
        self._orders = {}
        self._trade_handles = WeakValueDictionary()
        self._order_tags = {}
        self._indicators = []
        self._warmup = 0
        self._visible_indicators = None
        for name, value in params.items():
            if name.startswith("_") or not hasattr(self, name):
                raise AttributeError(f"declare strategy parameter {name!r} as a class attribute")
            setattr(self, name, value)

    @property
    def position(self) -> Position:
        """The combined open position."""
        return self._position

    @property
    def trades(self) -> tuple[Trade, ...]:
        """Open trades, oldest first."""
        return tuple(self._trade_handle(record) for record in self.positions)

    def _trade_handle(self, record):
        trade = self._trade_handles.get(record.id)
        if trade is None:
            trade = Trade(self, record)
            self._trade_handles[record.id] = trade
        return trade

    @property
    def closed_trades(self) -> tuple[Trade, ...]:
        """Closed trades, in the order they closed."""
        return tuple(Trade(self, self._snapshot.record(trade), closed=True)
                     for trade in self._broker._closed_trades())

    @property
    def orders(self) -> tuple[Order, ...]:
        """Orders waiting to fill, including the stops and targets of open trades."""
        self._refresh_orders(expose=True)
        return tuple(self._orders.values())

    def _refresh_orders(self, *, expose=False):
        live = {}
        for order_id, size, limit, stop, parent_id, contingent in self._broker._reference_orders():
            order = self._orders.get(order_id)
            if order is None:
                if not expose:
                    continue
                parent = None
                if parent_id is not None:
                    position = self._broker._position_by_id(parent_id)
                    parent = self._trade_handle(self._snapshot.record(position))
                order = Order(size, limit=limit, tag=parent.tag if parent else None, _stop=stop,
                              _broker=self._broker, _id=order_id, parent_trade=parent, _contingent=contingent)
            elif order.size != size:
                # A partial fill resizes the original contingent order in place.
                object.__setattr__(order, "size", size)
            live[order_id] = order
        for order_id in self._orders.keys() - live.keys():
            order = self._orders[order_id]
            if order._contingent and order.parent_trade.exit_bar is None:
                object.__setattr__(order, "_contingent", False)
        self._orders = live

    def I(self, func: Callable[..., Any], *args: Any, name: str | Sequence[str] | None = None,
          plot: bool = True, overlay: bool | None = None, color: Any = None,
          scatter: bool = False, **kwargs: Any) -> np.ndarray:
        """Declare an indicator. Call it in ``init()`` and assign the result to ``self``.

        ``func(*args, **kwargs)`` must return one value per bar, or one row per series
        for several lines. In ``next()`` the assigned attribute ends at the current bar.

        Leading NaN values delay the first ``next()`` until every indicator is ready,
        except for indicators with ``scatter=True``.

        ``name`` labels the indicator's columns in the trade table. ``plot`` and
        ``color`` are accepted for backtesting.py compatibility and have no effect.
        """
        if self._visible_indicators is not None:
            raise RuntimeError("register indicators in Strategy.init()")
        values = func(*args, **kwargs)
        if isinstance(values, pd.DataFrame):
            values = values.to_numpy().T
        values = np.asarray(values, dtype=float)
        if values.ndim == 2 and values.shape[0] == len(self.data):
            values = values.T
        if values.ndim not in (1, 2) or not values.size or values.shape[-1] != len(self.data):
            raise ValueError("indicator must return one value per bar for each series")
        indicator = values.view(_Indicator)
        labels = tuple(map(_indicator_label, args))
        keywords = {key: _indicator_label(value) for key, value in kwargs.items()}
        if name is None:
            parameters = ",".join(filter(None, (*labels, *keywords.values())))
            function = _indicator_label(func)
            name = f"{function}({parameters})" if parameters else function
        elif isinstance(name, str):
            name = name.format(*labels, **keywords)
        else:
            name = [label.format(*labels, **keywords) for label in name]
            if len(name) != np.atleast_2d(values).shape[0]:
                raise ValueError("indicator names must match the number of series")
        indicator.name = name
        indicator._index = self.data.index
        indicator.scatter = scatter
        if overlay is None:
            with np.errstate(divide="ignore", invalid="ignore"):
                price_ratio = values / self.data.Close
            overlay = ((.6 < price_ratio) & (price_ratio < 1.4)).mean() > .6
        indicator.overlay = overlay
        self._indicators.append(indicator)
        return indicator

    def buy(self, *, size: float = _FULL_EQUITY, limit: float | None = None, stop: float | None = None,
            sl: float | None = None, tp: float | None = None, tag: Any = None) -> Order:
        """Place a buy order and return it. It fills on the next bar at the earliest.

        Args:
            size: 1 or more is a whole number of units. Below 1 is a fraction of
                buying power, so 0.5 uses half of it. The default uses nearly all.
            limit: Buy at this price or lower.
            stop: Wait until the price rises to this level, then buy. With ``limit``
                this becomes a stop-limit order.
            sl: Stop-loss price for the new trade. Must be below the entry price.
            tp: Take-profit price for the new trade. Must be above the entry price.
            tag: Any value, copied to the trade and to the ``Tag`` column.

        Without ``limit`` or ``stop`` this is a market order. It closes opposite
        trades first, unless ``hedging=True``. An order that cannot be afforded when
        it would fill is dropped, with a warning after the run.
        """
        return self._submit_order(1, size, limit, stop, sl, tp, tag)

    def sell(self, *, size: float = _FULL_EQUITY, limit: float | None = None, stop: float | None = None,
             sl: float | None = None, tp: float | None = None, tag: Any = None) -> Order:
        """Place a sell order and return it. It fills on the next bar at the earliest.

        This opens a short trade if there is no long trade to close; use
        ``self.position.close()`` when you only want to exit. ``limit`` is a minimum
        price, ``stop`` triggers when the price falls to it, ``sl`` must be above the
        entry price and ``tp`` below it. See ``buy()`` for the rest.
        """
        return self._submit_order(-1, size, limit, stop, sl, tp, tag)

    def _submit_order(self, side, size, limit, stop, sl, tp, tag):
        if isinstance(size, (bool, np.bool_)) or not math.isfinite(size) or size <= 0:
            raise ValueError("size must be a positive number")
        if size >= 1 and int(size) != size:
            raise ValueError("size must be a fraction of buying power or a whole number of units")
        signed_size = side * float(size)
        order_id = self._broker._submit_reference_order(self._bar.close, signed_size, limit, stop, sl, tp)
        order = Order(signed_size, limit, sl, tp, tag, stop, self._broker, order_id)
        if tag is not None:
            self._order_tags[order_id] = tag
        self._orders[order_id] = order
        return order

    def execution_warmup(self) -> int:
        """Bars to skip until every indicator has a value. Called by the engine."""
        self._visible_indicators = {
            name: value for name, value in vars(self).items() if isinstance(value, _Indicator)
        }
        first_valid = (
            np.argmax(~np.isnan(np.atleast_2d(value)), axis=1).max()
            for value in self._visible_indicators.values() if not value.scatter
        )
        self._warmup = max(first_valid, default=0)
        return self._warmup


class _Indicator(_StrategyColumn):
    scatter = overlay = False


class _CompatDataView(_ReferenceDataView):
    __slots__ = ()

    def __getitem__(self, item):
        return self._visible_column(item)


class _CompatAdapter(_Adapter):
    _reference_data_view = _CompatDataView

    def next(self, bar, broker):
        self._advance(bar, broker)
        strategy = self._strategy
        if strategy._orders:
            strategy._refresh_orders()
        for name, values in strategy._visible_indicators.items():
            setattr(strategy, name, values[..., :len(strategy.data)])
        strategy.next()


class _GridParameters(dict):
    def __getattr__(self, name):
        try:
            return self[name]
        except KeyError as error:
            raise AttributeError(name) from error


class Backtest:
    """Run a backtesting.py-style strategy on the Rust engine.

        bt = Backtest(df, SmaCross, cash=10_000, commission=.0002)
        stats = bt.run()
        print(stats["Return [%]"], stats["_trades"])

    Args:
        data: DataFrame with Open, High, Low and Close columns, spelled exactly
            like that, and optionally Volume and columns of your own. Prices
            must not be missing. A DatetimeIndex is recommended.
        strategy: A ``backtestingfx.compat.Strategy`` subclass. Subclasses of
            ``backtesting.Strategy`` do not work.
        cash: Starting cash.
        spread: Spread as a fraction of price, paid on entry: 0.0002 is 0.02%.
        commission: Fraction of trade value charged on entry and on exit, a
            ``(fixed, fraction)`` pair, or a function ``f(size, price)``
            returning the fee. ``size`` is negative for short trades.
        margin: Fraction of a trade's value required as cash; 0.02 allows 50:1
            leverage.
        trade_on_close: Fill market orders at the close of the bar that placed
            them instead of at the next open.
        hedging: Allow long and short trades at once. When False, an opposite
            order closes existing trades first, oldest first.
        exclusive_orders: Each new order closes open trades and cancels other
            pending entries.
        finalize_trades: Close open trades on the last bar. When False they are
            left out of the trade table and a warning is given.

    ``plot()`` is not available yet.
    """

    def __init__(self, data: pd.DataFrame, strategy: type[Strategy], *, cash: float = 10_000,
                 spread: float = 0.,
                 commission: float | tuple[float, float] | Callable[[float, float], float] = 0.,
                 margin: float = 1., trade_on_close: bool = False, hedging: bool = False,
                 exclusive_orders: bool = False, finalize_trades: bool = False):
        if not isinstance(strategy, type) or not issubclass(strategy, Strategy):
            raise TypeError("strategy must be a backtestingfx.compat.Strategy subclass")
        if not isinstance(spread, Number) or not abs(spread) < 1:
            raise ValueError("spread must be a finite relative entry spread with magnitude below one")
        callback = commission if callable(commission) else None
        if callback is not None:
            commission = (0.0, 0.0)
        elif isinstance(commission, Number):
            commission = (0.0, commission)
        if not isinstance(commission, tuple) or len(commission) != 2:
            raise TypeError("commission must be a relative rate, (fixed, relative) tuple, or callable")
        fixed, relative = commission
        if not math.isfinite(fixed) or fixed < 0 or not -.1 <= relative < .1:
            raise ValueError("commission requires a nonnegative fixed fee and a relative rate in [-.1, .1)")
        for name, flag in (("trade_on_close", trade_on_close), ("finalize_trades", finalize_trades),
                           ("hedging", hedging), ("exclusive_orders", exclusive_orders)):
            if not isinstance(flag, bool):
                raise TypeError(f"{name} must be a bool")
        if not 0 < margin <= 1 or not math.isfinite(1 / margin):
            raise ValueError("margin must be greater than zero and at most one with finite leverage")
        self._engine = _FxBacktest(
            data, cash=cash, contract_size=1, data_mode="reference",
            trade_on_close=trade_on_close, finalize_trades=finalize_trades,
        )
        self._engine._reference_broker = (float(margin), float(spread), (float(fixed), float(relative)),
                                          hedging, exclusive_orders, callback)
        self._strategy = strategy

    def run(self, **kwargs: Any) -> pd.Series:
        """Run the strategy once and return a Series of results.

        Keyword arguments override strategy parameters: ``bt.run(fast=5, slow=20)``.
        Each must already be a class attribute of the strategy.

        Results use backtesting.py's names, such as ``"Return [%]"``,
        ``"Equity Final [$]"``, ``"Sharpe Ratio"``, ``"Max. Drawdown [%]"``,
        ``"# Trades"`` and ``"Win Rate [%]"``. ``"_trades"`` and ``"_equity_curve"``
        are DataFrames, and ``"_strategy"`` is the strategy instance.
        """
        strategy = self._strategy(None, None, kwargs)
        stats = self._engine._run_strategy(lambda: strategy, _CompatAdapter)
        for rejection in stats.order_rejections:
            warnings.warn(f"time={rejection.bar}: Broker canceled the order due to insufficient margin.",
                          UserWarning, stacklevel=2)
        for bar in stats.ambiguous_brackets:
            warnings.warn(
                f"({stats.index[bar]}) A contingent SL/TP order could execute in the same bar "
                "as its parent stop/limit order. Its intrabar order is ambiguous, so the "
                "contingent exit waits for a matching bar.",
                UserWarning, stacklevel=2,
            )
        for name, values in strategy._visible_indicators.items():
            setattr(strategy, name, values)
        if strategy._orders:
            strategy._refresh_orders()
        return _results(stats, strategy)

    def optimize(self, *, maximize: str | Callable[[pd.Series], float] = "SQN",
                 method: str = "grid", max_tries: float | None = None,
                 constraint: Callable[[Any], bool] | None = None, return_heatmap: bool = False,
                 return_optimization: bool = False, random_state: Any = None,
                 **kwargs: Any) -> Any:
        """Search strategy parameters and return the results of the best run.

            stats = bt.optimize(fast=range(5, 30, 5), slow=range(40, 100, 10),
                                maximize="Return [%]", constraint=lambda p: p.fast < p.slow)
            print(stats["_strategy"].fast, stats["_strategy"].slow)

        Args:
            maximize: Name of a result to maximize, or a function that takes the
                results and returns a number.
            method: "grid" tries the combinations. "sambo" uses earlier results to
                choose what to try next, between the lowest and highest value given
                for each numeric parameter. It needs
                ``pip install "backtestingfx[sambo]"`` and Python 3.10 or later.
            max_tries: Limit on runs. Up to 1 is a fraction of the grid, above 1 a
                number of runs. Grids sample randomly to meet it approximately.
                "sambo" defaults to 200.
            constraint: Function that takes the parameters, readable as ``p.fast``
                or ``p["fast"]``, and returns whether to try them.
            return_heatmap: Also return a Series of scores indexed by parameters.
            return_optimization: Also return SAMBO's own result object.
            random_state: Seed for repeatable sampling or SAMBO search.
            **kwargs: Values to try for each strategy parameter.

        Returns:
            The Series from ``run()`` for the best parameters. With
            ``return_heatmap`` or ``return_optimization``, a tuple of that Series
            followed by the extra results in that order.

        Grid runs use one process per CPU on Linux and run one at a time elsewhere.
        """
        if method == "skopt":
            warnings.warn("method='skopt' is deprecated; use method='sambo'.",
                          DeprecationWarning, stacklevel=2)
            method = "sambo"
        if method not in ("grid", "sambo"):
            raise ValueError(f"method must be 'grid' or 'sambo', got {method!r}")
        if return_optimization and method != "sambo":
            raise ValueError("return_optimization=True requires method='sambo'")
        if not isinstance(maximize, str) and not callable(maximize):
            raise TypeError("maximize must be a result key or a callable")
        if constraint is not None and not callable(constraint):
            raise TypeError("constraint must be callable")
        if max_tries is not None and (not math.isfinite(max_tries) or max_tries <= 0):
            raise ValueError("max_tries must be positive")
        if not kwargs:
            raise ValueError("optimize requires at least one parameter")
        ranges = {name: tuple(value) if pd.api.types.is_list_like(value) else (value,)
                  for name, value in kwargs.items()}
        if any(not values for values in ranges.values()):
            raise ValueError("optimization parameter ranges must be nonempty")

        def admissible():
            for values in itertools.product(*ranges.values()):
                params = _GridParameters(zip(ranges, values))
                if constraint is None or constraint(params):
                    yield values, params

        def grid_size():
            size = math.prod(map(len, ranges.values()))
            if constraint is not None and size < 10_000:
                return sum(1 for _ in admissible())
            return size

        if method == "sambo":
            if max_tries is None:
                budget = 200
            elif max_tries <= 1:
                budget = max(1, int(max_tries * grid_size()))
            else:
                if int(max_tries) != max_tries:
                    raise ValueError("SAMBO max_tries must be a fraction or a whole number")
                budget = int(max_tries)
            return self._optimize_sambo(
                ranges, maximize, constraint, budget=budget, random_state=random_state,
                return_heatmap=return_heatmap, return_optimization=return_optimization,
            )

        fraction = 1.0
        if max_tries is not None:
            if max_tries <= 1:
                fraction = max_tries
            else:
                size = grid_size()
                fraction = max_tries / size if size else 0.0
        random = np.random.default_rng(random_state).random

        combinations = [params for _, params in admissible()
                        if fraction >= 1 or random() <= fraction]
        if not combinations:
            raise ValueError("No admissible parameter combinations to test")

        def evaluate(params):
            stats = self.run(**params)
            return _public_metrics(stats) if stats["# Trades"] else None

        def score(stats):
            if stats is None:
                return np.nan
            if not isinstance(maximize, str):
                return maximize(stats)
            if maximize not in stats.index:
                raise ValueError(f"unsupported optimization objective {maximize!r}")
            return stats[maximize]

        # Score in this process so a stateful objective sees every result in order.
        index = pd.MultiIndex.from_tuples([tuple(params.values()) for params in combinations],
                                          names=list(ranges))
        heatmap = pd.Series([score(stats) for stats in _parallel_map(evaluate, combinations)],
                            index=index, name=maximize if isinstance(maximize, str) else None,
                            dtype=float)
        best = 0 if heatmap.isna().all() else int(np.nanargmax(heatmap.to_numpy()))
        result = self.run(**combinations[best])
        if isinstance(maximize, str) and maximize not in result.index:
            raise ValueError(f"unsupported optimization objective {maximize!r}")
        return (result, heatmap) if return_heatmap else result

    def _optimize_sambo(self, ranges, maximize, constraint, *, budget, random_state,
                        return_heatmap, return_optimization):
        if sys.version_info < (3, 10):
            raise ImportError("method='sambo' requires Python 3.10 or newer")
        try:
            from sambo import minimize
        except ImportError as error:
            raise ImportError("method='sambo' requires the SAMBO extra: pip install 'backtestingfx[sambo]'") from error

        bounds = []
        for values in ranges.values():
            array = np.asarray(values)
            kind = array.dtype.kind
            if kind in "mM":
                array = array.astype(np.int64)
                kind = "i"
            if kind in "iu":
                # SAMBO uses an exclusive upper bound for integer dimensions.
                bounds.append((int(array.min()), int(array.max()) + 1))
            elif kind == "f":
                bounds.append((float(array.min()), float(array.max())))
            else:
                bounds.append(array.tolist())

        @lru_cache()
        def evaluate(values):
            stats = self.run(**dict(zip(ranges, values)))
            if isinstance(maximize, str):
                if maximize not in stats.index:
                    raise ValueError(f"unsupported optimization objective {maximize!r}")
                score = stats[maximize]
            else:
                score = maximize(stats)
            # The reference gives undefined scores (e.g. SQN with no trades) zero weight.
            return 0.0 if pd.isna(score) else -score

        def admissible(values):
            return constraint is None or constraint(_GridParameters(zip(ranges, values)))

        optimum = minimize(
            fun=lambda values: evaluate(tuple(values)), bounds=bounds, constraints=admissible,
            max_iter=budget, method="sceua", rng=random_state,
        )
        stats = self.run(**dict(zip(ranges, optimum.x)))
        output = [stats]
        if return_heatmap:
            scores = dict(zip(map(tuple, optimum.xv), -optimum.funv))
            index = pd.MultiIndex.from_tuples(list(scores), names=list(ranges))
            name = maximize if isinstance(maximize, str) else None
            output.append(pd.Series(list(scores.values()), index=index, name=name).sort_index())
        if return_optimization:
            output.append(optimum)
        return tuple(output) if len(output) > 1 else stats
