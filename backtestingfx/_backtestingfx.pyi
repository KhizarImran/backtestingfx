"""Type information for the compiled engine."""

from collections.abc import Mapping, Sequence
from typing import Any, final


@final
class Bar:
    """One OHLCV bar. Prices are midpoints."""

    def __new__(cls, timestamp: int, open: float, high: float, low: float, close: float, volume: float) -> Bar: ...

    @property
    def timestamp(self) -> int:
        """Start of the bar in Unix seconds, UTC. A row number with ``data_mode="reference"``."""

    @property
    def open(self) -> float:
        """Opening price."""

    @property
    def high(self) -> float:
        """Highest price."""

    @property
    def low(self) -> float:
        """Lowest price."""

    @property
    def close(self) -> float:
        """Closing price."""

    @property
    def volume(self) -> float:
        """Volume, or 0 if the data had none."""


@final
class Position:
    """A snapshot of an open position. It does not update; read ``Strategy.positions`` again."""

    @property
    def id(self) -> int:
        """Identifier for ``close_position()``, ``close_partial()`` and ``update_sl()``."""

    @property
    def entry_order_id(self) -> int | None:
        """Internal order identifier, used by ``backtestingfx.compat``."""

    @property
    def entry_price(self) -> float:
        """Fill price, including half the spread."""

    @property
    def lot_size(self) -> float:
        """Lots still open. Always positive; see ``is_long``."""

    @property
    def is_long(self) -> bool:
        """True for long, False for short."""

    @property
    def entry_timestamp(self) -> int:
        """Timestamp of the bar on which it opened."""

    @property
    def stop_loss(self) -> float | None:
        """Stop-loss price, or None."""

    @property
    def take_profit(self) -> float | None:
        """Take-profit price, or None."""

    @property
    def swap(self) -> float:
        """Overnight financing so far on the open lots, already included in cash."""


@final
class Trade:
    """A closed trade. Each partial close is recorded as its own trade."""

    @property
    def position_id(self) -> int:
        """The ``id`` of the position it closed."""

    @property
    def entry_order_id(self) -> int | None:
        """Internal order identifier, used by ``backtestingfx.compat``."""

    @property
    def entry_price(self) -> float:
        """Entry fill price, including half the spread."""

    @property
    def exit_price(self) -> float:
        """Exit fill price, including half the spread."""

    @property
    def lot_size(self) -> float:
        """Lots closed. Always positive; see ``is_long``."""

    @property
    def is_long(self) -> bool:
        """True for long, False for short."""

    @property
    def pnl(self) -> float:
        """Net profit or loss in account currency, after commission and swap."""

    @property
    def commission(self) -> float:
        """Entry and exit commission for the closed lots."""

    @property
    def entry_timestamp(self) -> int:
        """Timestamp of the entry bar."""

    @property
    def exit_timestamp(self) -> int:
        """Timestamp of the exit bar."""

    @property
    def stop_loss(self) -> float | None:
        """Stop-loss price at the close, or None. Not kept for partial closes."""

    @property
    def take_profit(self) -> float | None:
        """Take-profit price at the close, or None. Not kept for partial closes."""

    @property
    def swap(self) -> float:
        """Overnight financing for the closed lots, already included in ``pnl``."""


@final
class SwapCharge:
    """One overnight financing payment on a position."""

    @property
    def position_id(self) -> int:
        """The ``id`` of the position."""

    @property
    def timestamp(self) -> int:
        """Rollover time in Unix seconds, UTC."""

    @property
    def lot_size(self) -> float:
        """Lots open at rollover."""

    @property
    def is_long(self) -> bool:
        """True for long, False for short."""

    @property
    def multiplier(self) -> float:
        """Days charged, such as 3 on a triple-swap day."""

    @property
    def amount(self) -> float:
        """Account currency paid. Negative is a charge."""


@final
class Stats:
    """Results of a run, returned by ``Backtest.run()``. Print it for a summary.

    Money is in account currency and values ending in ``_pct`` are percentages.
    """

    @property
    def initial_cash(self) -> float:
        """Starting balance."""

    @property
    def final_cash(self) -> float:
        """Balance at the end, excluding open positions."""

    @property
    def final_equity(self) -> float:
        """Balance at the end, including open positions."""

    @property
    def open_positions(self) -> list[Position]:
        """Positions still open at the end."""

    @property
    def total_return_pct(self) -> float:
        """Return on the starting balance, as a percentage."""

    @property
    def num_trades(self) -> int:
        """Closed trades. Each partial close counts."""

    @property
    def num_wins(self) -> int:
        """Trades with a net profit."""

    @property
    def win_rate_pct(self) -> float:
        """Percentage of trades with a net profit, or 0 without trades."""

    @property
    def avg_pnl(self) -> float:
        """Average net profit or loss per trade."""

    @property
    def best_trade(self) -> float:
        """Largest net profit of a single trade."""

    @property
    def worst_trade(self) -> float:
        """Largest net loss, or smallest profit, of a single trade."""

    @property
    def profit_factor(self) -> float:
        """Total profit divided by total loss. Infinite when no trade lost money."""

    @property
    def max_drawdown_pct(self) -> float:
        """Largest fall from a peak in equity, as a positive percentage."""

    @property
    def sharpe_ratio(self) -> float:
        """Mean divided by standard deviation of returns per bar. Not annualized."""

    @property
    def equity_curve(self) -> list[float]:
        """Starting balance, then equity after each bar, so one longer than the data."""

    @property
    def trades(self) -> list[Trade]:
        """Closed trades, in the order they closed."""

    @property
    def total_swap(self) -> float:
        """Total overnight financing. Negative is a cost."""

    @property
    def swap_charges(self) -> list[SwapCharge]:
        """Each overnight financing payment."""

    @property
    def order_rejections(self) -> list[OrderRejection]:
        """Orders refused, for example for insufficient margin."""

    @property
    def ambiguous_brackets(self) -> list[int]:
        """Bars on which ``backtestingfx.compat`` deferred a stop or target to a later bar."""

    @property
    def margin(self) -> MarginConfig | None:
        """The margin settings used, or None."""

    @property
    def account_status(self) -> str:
        """"unrestricted" without margin, otherwise "active", "liquidated" or "failed"."""

    @property
    def liquidation(self) -> Liquidation | None:
        """Details of the stop-out that ended trading, or None."""


@final
class MarginConfig:
    """Leverage and stop-out settings for ``Backtest(margin=...)``.

    ``leverage`` of 30 requires 1/30 of a position's value as margin. The account is
    liquidated, and stops trading, when equity falls to ``maintenance_ratio`` times the
    used margin.
    """

    def __new__(cls, leverage: float, maintenance_ratio: float = 0.5) -> MarginConfig: ...

    @property
    def leverage(self) -> float:
        """Position value allowed per unit of margin. At least 1."""

    @property
    def maintenance_ratio(self) -> float:
        """Fraction of used margin at which the account is stopped out, between 0 and 1."""


@final
class OrderRejection:
    """A refused order."""

    @property
    def timestamp(self) -> int:
        """Timestamp of the bar on which it was refused."""

    @property
    def is_long(self) -> bool:
        """True for a buy, False for a sell."""

    @property
    def lot_size(self) -> float:
        """Lots requested."""

    @property
    def price(self) -> float:
        """Midpoint price at the time."""

    @property
    def equity_after_entry(self) -> float | None:
        """Equity the account would have had, or None if not calculated."""

    @property
    def required_margin(self) -> float | None:
        """Margin the account would have needed, or None if not calculated."""

    @property
    def reason(self) -> str:
        """"insufficient_margin", "account_liquidated" or "arithmetic_overflow"."""


@final
class OrderResult:
    """What happened to an order from ``Strategy.buy()`` or ``Strategy.sell()``."""

    @property
    def accepted(self) -> bool:
        """Whether the order filled immediately. False while ``pending``."""

    @property
    def pending(self) -> bool:
        """Whether the order is waiting for the next bar."""

    @property
    def position_id(self) -> int | None:
        """The ``id`` of the new position, or None if it has not filled."""

    @property
    def reason(self) -> str | None:
        """Why the order was refused, or None."""


@final
class Liquidation:
    """Details of a margin stop-out."""

    @property
    def timestamp(self) -> int:
        """Timestamp of the bar on which it happened."""

    @property
    def price(self) -> float:
        """Midpoint price at which positions were closed."""

    @property
    def equity_before(self) -> float:
        """Equity that triggered it."""

    @property
    def used_margin(self) -> float:
        """Margin in use at the time."""

    @property
    def positions_closed(self) -> int:
        """Number of positions closed."""

    @property
    def cash_after(self) -> float:
        """Balance afterwards. Can be negative."""

    @property
    def reason(self) -> str:
        """"maintenance_margin" or "nonpositive_equity"."""


@final
class SwapConfig:
    """Overnight financing for ``Backtest(swap=...)``.

    ``long`` and ``short`` are account currency per lot per day: negative is a charge.
    They apply once a day at ``rollover_time`` ("HH:MM") in ``timezone``.

    ``weekday_multipliers`` has seven values starting on Monday and defaults to
    ``[1, 1, 3, 1, 1, 0, 0]``. ``date_multipliers`` overrides single days, such as
    ``{"2026-12-25": 0}``.
    """

    def __new__(cls, long: float = 0.0, short: float = 0.0, *, timezone: str = "UTC", rollover_time: str = "00:00", weekday_multipliers: Sequence[float] | None = None, date_multipliers: Mapping[str, float] | None = None) -> SwapConfig: ...

    @property
    def long(self) -> float:
        """Account currency per lot per day for long positions."""

    @property
    def short(self) -> float:
        """Account currency per lot per day for short positions."""

    @property
    def timezone(self) -> str:
        """Name of the rollover timezone."""

    @property
    def rollover_time(self) -> str:
        """Rollover time as "HH:MM"."""

    @property
    def weekday_multipliers(self) -> list[float]:
        """Days charged on each weekday, starting on Monday."""

    @property
    def date_multipliers(self) -> dict[str, float]:
        """Days charged on specific dates."""


@final
class Broker:
    """Low-level account used by the engine. Most strategies should use the ``Strategy``
    methods, which fill in ``price`` and ``timestamp``.
    """

    def __new__(cls, initial_cash: float, commission: float, spread: float, contract_size: float, quote_to_account: float, *, margin: MarginConfig | None = None) -> Broker: ...

    @property
    def cash(self) -> float:
        """Cash balance, excluding open profit or loss."""

    @property
    def total_swap(self) -> float:
        """Overnight financing paid so far."""

    def positions(self) -> list[Position]:
        """Snapshots of the open positions."""

    @property
    def position_count(self) -> int:
        """Number of open positions."""

    @property
    def has_positions(self) -> bool:
        """Whether any position is open."""

    @property
    def margin(self) -> MarginConfig | None:
        """The margin settings, or None."""

    @property
    def account_status(self) -> str:
        """"unrestricted", "active", "liquidated" or "failed"."""

    @property
    def liquidation(self) -> Liquidation | None:
        """Details of the stop-out, or None."""

    @property
    def order_rejections(self) -> list[OrderRejection]:
        """Orders refused so far."""

    def used_margin(self, price: float) -> float:
        """Margin held by open positions at ``price``."""

    def free_margin(self, price: float) -> float:
        """Equity minus used margin at ``price``."""

    def buy(self, price: float, lot_size: float, timestamp: int, stop_loss: float | None, take_profit: float | None) -> OrderResult:
        """Open a long position at midpoint ``price`` plus half the spread."""

    def sell(self, price: float, lot_size: float, timestamp: int, stop_loss: float | None, take_profit: float | None) -> OrderResult:
        """Open a short position at midpoint ``price`` minus half the spread."""

    def close_position(self, id: int, price: float, timestamp: int) -> None:
        """Close one position. Does nothing if it is not open."""

    def close_partial(self, id: int, lot_size: float, price: float, timestamp: int) -> None:
        """Close part of a position."""

    def update_sl(self, id: int, stop_loss: float) -> bool:
        """Move a stop loss. Returns False if the position is not open."""

    def close_all(self, price: float, timestamp: int) -> None:
        """Close every position."""

    def equity(self, current_price: float) -> float:
        """Cash plus open profit or loss at ``current_price``."""


@final
class Engine:
    """Low-level simulation loop. Use ``Backtest`` instead."""

    def __new__(cls, data: list[Bar], initial_cash: float, commission: float, spread: float, contract_size: float, quote_to_account: float, *, swap: SwapConfig | None = None, margin: MarginConfig | None = None) -> Engine: ...

    def run(self, strategy: Any) -> Stats:
        """Run an object with ``init(bars)`` and ``next(bar, broker)`` methods."""

    def run_native_sma(self, fast: int, slow: int, lot_size: float) -> Stats:
        """Run a built-in moving average crossover. Used by the benchmarks."""
