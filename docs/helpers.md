# Strategy helpers

`backtestingfx.lib` matches the names in `backtesting.lib`. The helpers work with
`backtestingfx.compat`, not with the FX API.

## Setup

```python
import pandas as pd

URL = "https://raw.githubusercontent.com/KhizarImran/backtestingfx/main/data/EURUSD_1H.csv"
df = pd.read_csv(URL)
df.index = pd.to_datetime(df.pop("timestamp"), utc=True)
df = df.rename(columns=str.capitalize)
```

## Functions for `next()`

| Function | Returns |
| --- | --- |
| `crossover(a, b)` | `True` if `a` crossed above `b` on this bar |
| `cross(a, b)` | `True` if they crossed in either direction |
| `barssince(condition, default=inf)` | Bars since `condition` was last true |
| `quantile(series, q)` | The value at quantile `q`, from 0 to 1 |
| `quantile(series)` | The fraction of earlier values below the latest one |

For `crossover` and `cross`, either argument can be a number, such as
`crossover(self.rsi, 30)`.

```python
from backtestingfx.lib import barssince, crossover, quantile

print(crossover([1, 3], [2, 2]), barssince([True, False, False]), quantile([1, 2, 3, 4], 0.5))
```

```text
True 2 2.5
```

## Trade from an array of signals

`SignalStrategy` places orders from arrays with one value per bar. A positive
`entry_size` buys and a negative one sells, with the same meaning as `size` in `buy()`. A
positive `exit_portion` closes that fraction of long trades, and a negative one closes
short trades.

```python
import numpy as np
import pandas as pd
from backtestingfx.compat import Backtest
from backtestingfx.lib import SignalStrategy

class SmaSignals(SignalStrategy):
    def init(self):
        super().init()
        close = pd.Series(self.data.Close)
        above = close.rolling(10).mean() > close.rolling(50).mean()
        change = above.astype(int).diff().fillna(0)
        self.set_signal(entry_size=np.where(change > 0, 1000, 0),
                        exit_portion=np.where(change < 0, 1, 0))

stats = Backtest(df, SmaSignals, finalize_trades=True).run()
print(stats["# Trades"])
```

```text
34
```

## Trailing stop loss

`TrailingStrategy` gives every open trade a stop that follows the price and only moves in
the trade's favor. The distance is a multiple of the average true range (ATR).

```python
from backtestingfx.compat import Backtest
from backtestingfx.lib import TrailingStrategy

class TrailingEntry(TrailingStrategy):
    def init(self):
        super().init()
        self.set_atr_periods(50)
        self.set_trailing_sl(4)

    def next(self):
        super().next()
        if not self.position:
            self.buy(size=1000)

stats = Backtest(df, TrailingEntry, finalize_trades=True).run()
print(stats["# Trades"])
```

```text
50
```

The defaults are 100 bars and 6 times ATR. `set_trailing_pct(0.05)` sets a distance of
about 5% of the price instead.

## Several datasets

`MultiBacktest` runs one strategy on each DataFrame and returns one column per dataset,
numbered from 0. Here the two datasets are halves of the sample:

```python
from backtestingfx.lib import MultiBacktest

results = MultiBacktest([df.iloc[:1000], df.iloc[1000:]], TrailingEntry,
                        cash=10_000, finalize_trades=True).run()
print(results.loc["# Trades"].tolist())
```

```text
[24, 26]
```

`MultiBacktest(...).optimize(...)` takes the same arguments as `Backtest.optimize()` and
returns the scores with one column per dataset.

## Fractions of a unit

Order sizes in `backtestingfx.compat` are whole units. For assets such as BTC, use
`FractionalBacktest`, where sizes count multiples of `fractional_unit`. This example
scales the sample to a price near 59,000:

```python
from backtestingfx.compat import Strategy
from backtestingfx.lib import FractionalBacktest

class BuyOnce(Strategy):
    def next(self):
        if len(self.data) == 2:
            self.buy(size=5)

asset = df[["Open", "High", "Low", "Close"]] * 50_000
stats = FractionalBacktest(asset, BuyOnce, fractional_unit=0.01, finalize_trades=True).run()
trade = stats["_trades"].iloc[0]
print(trade["Size"], round(trade["EntryPrice"]))
```

```text
0.05 59048
```

Inside the strategy, prices in `self.data` are multiplied by `fractional_unit`. The trade
table shows real sizes and prices.

## Statistics for some of the trades

`compute_stats` recalculates the results for a subset of trades, or with a risk-free
rate. `risk_free_rate=0.02` is 2% a year.

```python
from backtestingfx.compat import Backtest
from backtestingfx.lib import compute_stats

stats = Backtest(df, TrailingEntry, finalize_trades=True).run()
trades = stats["_trades"]
winners = compute_stats(stats=stats, data=df, trades=trades[trades["PnL"] > 0],
                        risk_free_rate=0.02)
print(winners["Win Rate [%]"])
```

```text
100.0
```
