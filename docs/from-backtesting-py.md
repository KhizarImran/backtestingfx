# Moving from backtesting.py

`backtestingfx.compat` runs strategies written for backtesting.py 0.6.6. Change the
imports and keep the strategy class:

```diff
-from backtesting import Backtest, Strategy
-from backtesting.lib import crossover
+from backtestingfx.compat import Backtest, Strategy
+from backtestingfx.lib import crossover
```

You do not need backtesting.py installed.

## A complete example

```python
import pandas as pd
from backtestingfx.compat import Backtest, Strategy
from backtestingfx.lib import crossover

URL = "https://raw.githubusercontent.com/KhizarImran/backtestingfx/main/data/EURUSD_1H.csv"
df = pd.read_csv(URL)
df.index = pd.to_datetime(df.pop("timestamp"), utc=True)
df = df.rename(columns=str.capitalize)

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

bt = Backtest(df, SmaCross, cash=10_000, commission=.0002)
stats = bt.run()
print(stats["# Trades"], round(stats["Return [%]"], 2), round(stats["Sharpe Ratio"], 2))
```

```text
34 -0.41 -2.87
```

`run()` returns a pandas Series with backtesting.py's names. `stats["_trades"]` and
`stats["_equity_curve"]` are DataFrames.

## Change parameters for one run

Declare parameters as class attributes, then pass new values to `run()`:

```python
stats = bt.run(fast=20, slow=50)
print(stats["_strategy"].fast, stats["# Trades"])
```

```text
20 23
```

A name that is not a class attribute raises an `AttributeError`.

## What is different

- **`bt.plot()` is not available.** Use `stats["_equity_curve"]` and `stats["_trades"]`
  with your own plotting library.
- **`plot_heatmaps`, `resample_apply` and `random_ohlc_data` are missing** from
  `backtestingfx.lib`.
- **Grid searches use every CPU on Linux only.** On macOS and Windows they run one
  combination at a time.
- **Warnings about canceled orders appear after the run**, not during it.

[Full coverage table](https://github.com/KhizarImran/backtestingfx/blob/main/COMPATIBILITY.md#coverage-matrix).

## If a trade is missing

backtesting.py behaves the same way in these cases:

- **The trade is still open on the last bar.** It is left out of `_trades` and you get a
  warning. Pass `finalize_trades=True` to close it.
- **The account cannot afford the order.** It is canceled with a warning. Pass `margin=`
  to allow leverage: `margin=0.02` is 50:1.
- **An indicator has not warmed up.** `next()` starts once every indicator has a value.
