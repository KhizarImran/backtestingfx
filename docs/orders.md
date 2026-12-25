# Orders, stops and targets

Limit and stop entry orders are available in `backtestingfx.compat`. The
[FX API](#fx-api) has market orders with a stop loss and take profit.

## Setup

```python
import pandas as pd

URL = "https://raw.githubusercontent.com/KhizarImran/backtestingfx/main/data/EURUSD_1H.csv"
df = pd.read_csv(URL)
df.index = pd.to_datetime(df.pop("timestamp"), utc=True)
df = df.rename(columns=str.capitalize)
```

## Order types

`buy()` and `sell()` take keyword arguments only.

| Order | Call | Fills |
| --- | --- | --- |
| Market | `self.buy(size=1000)` | At the next bar's open |
| Limit | `self.buy(size=1000, limit=1.17)` | At 1.17 or lower |
| Stop | `self.buy(size=1000, stop=1.19)` | Once the price rises to 1.19 |
| Stop-limit | `self.buy(size=1000, stop=1.19, limit=1.191)` | At 1.191 or lower, after the price rises to 1.19 |

For `sell()`, a limit fills at that price or higher, and a stop triggers when the price
falls to it. Limit and stop orders wait until they fill or you cancel them.

## Order size

| `size` | Meaning |
| --- | --- |
| `1000` | 1,000 units |
| `0.5` | Half of buying power |
| Not given | Nearly all buying power |

Values above 1 must be whole numbers, so `size=1.5` raises a `ValueError`.

## Limit order with a stop loss and take profit

```python
from backtestingfx.compat import Backtest, Strategy

class BuyTheDip(Strategy):
    def next(self):
        if not self.position and not self.orders:
            price = self.data.Close[-1]
            self.buy(size=1000, limit=price - 0.0020, sl=price - 0.0060, tp=price + 0.0040)

stats = Backtest(df, BuyTheDip, finalize_trades=True).run()
trade = stats["_trades"].iloc[0]
print(trade["EntryPrice"], trade["SL"], trade["TP"], trade["ExitPrice"])
```

```text
1.17898 1.17498 1.18498 1.18498
```

For a buy, `sl` must be below the entry price and `tp` above it. For a sell it is the
other way round. Anything else raises a `ValueError`.

## Cancel an order

`buy()` and `sell()` return the order. `self.orders` lists every waiting order, including
the stops and targets of open trades.

```python
from backtestingfx.compat import Backtest, Strategy

class CancelAfterFiveBars(Strategy):
    def next(self):
        if len(self.data) == 100:
            self.order = self.buy(size=1000, limit=1.0)
        if len(self.data) == 105:
            self.order.cancel()
            print(len(self.orders))

stats = Backtest(df, CancelAfterFiveBars).run()
```

```text
0
```

Canceling an order that has already filled or been canceled raises a `ValueError`.

## Move a stop and close part of a trade

Assign to `trade.sl` or `trade.tp` to move the level, or assign `None` to remove it.

```python
from backtestingfx.compat import Backtest, Strategy

class ScaleOut(Strategy):
    def next(self):
        price = self.data.Close[-1]
        if len(self.data) == 100:
            self.buy(size=1000, sl=price - 0.0050)
        for trade in self.trades:
            if trade.size == 1000 and price > trade.entry_price + 0.0020:
                trade.close(portion=0.5)
                trade.sl = trade.entry_price

stats = Backtest(df, ScaleOut, finalize_trades=True).run()
print(stats["_trades"]["Size"].tolist())
```

```text
[500, 500]
```

`self.position.close()` closes every open trade. Closes fill on the next bar, like other
market orders.

## Long and short at the same time

By default, a sell closes long trades first, oldest first, and opens a short only with
what is left. Pass `hedging=True` to keep both:

```python
from backtestingfx.compat import Backtest, Strategy

class BuyThenSell(Strategy):
    def next(self):
        if len(self.data) == 10:
            self.buy(size=1000)
        if len(self.data) == 20:
            self.sell(size=400)
        if len(self.data) == 30:
            print([trade.size for trade in self.trades])

Backtest(df, BuyThenSell, finalize_trades=True).run()
Backtest(df, BuyThenSell, finalize_trades=True, hedging=True).run()
```

```text
[600]
[1000, -400]
```

`exclusive_orders=True` makes each new order close the open trades and cancel other
waiting entries.

## FX API

The FX API uses lots and has no limit or stop entries. Each `buy()` or `sell()` opens a
separate position:

```python
from backtestingfx import Backtest as FxBacktest, Strategy as FxStrategy

class TrailingStop(FxStrategy):
    def next(self):
        price = self.data[-1].close
        if not self.has_positions:
            self.buy(lot_size=0.1, stop_loss=price - 0.0050)
            return
        position = self.positions[0]
        if price - 0.0050 > position.stop_loss:
            self.update_sl(position.id, price - 0.0050)

stats = FxBacktest(df, TrailingStop, spread=0.0001).run()
print(stats.num_trades)
```

```text
31
```

| Method | What it does |
| --- | --- |
| `self.update_sl(id, stop_loss)` | Moves the stop loss, in either direction |
| `self.close_partial(id, lot_size)` | Closes some of a position |
| `self.close_position(id)` | Closes one position |
| `self.close_all()` | Closes every position |

If a bar reaches both the stop and the target, the stop fills first, unless the bar opened
at or beyond the target.
[Full stop and target rules](https://github.com/KhizarImran/backtestingfx#intrabar-stop-loss-and-take-profit-policy).
