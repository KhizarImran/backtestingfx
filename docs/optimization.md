# Optimization

Both APIs have `Backtest.optimize()`, and they work differently:

| | FX signal grid | Strategy grid | SAMBO search |
| --- | --- | --- | --- |
| Import from | `backtestingfx` | `backtestingfx.compat` | `backtestingfx.compat` |
| You provide | A function returning target lots per bar | A `Strategy` class | A `Strategy` class |
| Tries | Every combination | Every combination, or a random sample | Up to a set number of runs, guided by earlier results |
| Runs in parallel | Yes, on Rust threads | Linux only, one process per CPU | No |
| Stops, targets, position logic | No | Yes | Yes |

## Setup

```python
import pandas as pd

URL = "https://raw.githubusercontent.com/KhizarImran/backtestingfx/main/data/EURUSD_1H.csv"
df = pd.read_csv(URL)
df.index = pd.to_datetime(df.pop("timestamp"), utc=True)
```

## FX signal grid

Write a function that takes the DataFrame and one value for each parameter. It returns
the position to hold on every bar: positive lots for long, negative for short, `0.0` for
flat.

```python
import numpy as np
from backtestingfx import Backtest

def sma_cross(df, fast, slow):
    fast_sma = df["close"].rolling(fast).mean()
    slow_sma = df["close"].rolling(slow).mean()
    return np.where(fast_sma > slow_sma, 0.1, 0.0)

bt = Backtest(df, cash=10_000, commission=3.5)
results = bt.optimize(sma_cross, maximize="total_return_pct",
                      fast=range(5, 26), slow=range(30, 101, 5))

params, stats = results[0]
print(len(results), params, round(stats.total_return_pct, 2))
```

```text
315 {'fast': 19, 'slow': 50} -0.52
```

- `maximize` is the name of any numeric [`Stats` field](https://github.com/KhizarImran/backtestingfx#stats).
- `results` is a list of `(params, stats)` pairs, best first.
- A signal containing NaN raises a `ValueError`. Use `0.0` while indicators warm up, as
  `np.where` does here.
- When the target changes, the whole position is closed and reopened at the new size, and
  both sides pay costs.

## Strategy grid

Pass a list or range for each class attribute you want to vary:

```python
import pandas as pd
from backtestingfx.compat import Backtest, Strategy
from backtestingfx.lib import crossover

def sma(values, window):
    return pd.Series(values).rolling(window).mean()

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

data = df.rename(columns=str.capitalize)
bt = Backtest(data, SmaCross, cash=10_000, commission=.0002)
stats, heatmap = bt.optimize(
    fast=range(5, 30, 5), slow=range(10, 60, 10),
    maximize="Return [%]",
    constraint=lambda p: p.fast < p.slow,
    return_heatmap=True,
)
print(stats["_strategy"].fast, stats["_strategy"].slow, round(stats["Return [%]"], 2))
```

```text
20 50 -0.17
```

- `stats` is the result of the best run. `heatmap` is a Series of scores indexed by
  parameter values.
- `maximize` is a result name or a function. It defaults to `"SQN"`.
- `max_tries=100` runs a random sample of about 100 combinations. Add `random_state=0` to
  get the same sample again.

To score runs your own way, pass a function that takes the results and returns a number:

```python
def return_over_drawdown(stats):
    return stats["Return [%]"] / (1 + abs(stats["Max. Drawdown [%]"]))

stats = bt.optimize(fast=[5, 10], slow=[40, 50], maximize=return_over_drawdown)
```

## SAMBO search

For a grid too large to run in full, SAMBO chooses each new combination from the results
so far. It needs Python 3.10 or later and `pip install "backtestingfx[sambo]"`.

```python
stats, heatmap = bt.optimize(
    fast=range(5, 31), slow=range(40, 101),
    maximize="Return [%]", method="sambo",
    max_tries=40, random_state=0, return_heatmap=True,
)
```

It searches between the lowest and highest value given for each numeric parameter, so it
can try numbers that are not in your list. `max_tries` defaults to 200.

## Check the result on other data

A search picks whatever worked on the data you gave it, which may not work on other data.
Search on one part of the history, then run the winner on a later part:

```python
from backtestingfx.compat import Backtest

search, check = data.iloc[:1400], data.iloc[1400:]
best = Backtest(search, SmaCross, commission=.0002).optimize(
    fast=range(5, 30, 5), slow=range(40, 100, 10), maximize="Return [%]")

winner = best["_strategy"]
result = Backtest(check, SmaCross, commission=.0002).run(fast=winner.fast, slow=winner.slow)
print(round(best["Return [%]"], 2), round(result["Return [%]"], 2))
```

```text
0.02 -0.28
```

Here the best search result was a small gain, and the same parameters lost money on the
later data.
