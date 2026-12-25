# Getting started

backtestingfx tests trading strategies on historical price bars. The simulation is
written in Rust and you write the strategy in Python.

## Install

```bash
pip install backtestingfx
```

Python 3.9 or later is required. Two features need extra packages:

```bash
pip install "backtestingfx[report]"   # HTML reports
pip install "backtestingfx[sambo]"    # SAMBO parameter search, Python 3.10+
```

## Load price data

Use a DataFrame with one row per bar, oldest first, and a `DatetimeIndex`. The examples
in these guides use 2,000 hourly EURUSD bars from the repository:

```python
import pandas as pd

URL = "https://raw.githubusercontent.com/KhizarImran/backtestingfx/main/data/EURUSD_1H.csv"
df = pd.read_csv(URL)
df.index = pd.to_datetime(df.pop("timestamp"), utc=True)
df = df[["open", "high", "low", "close", "volume"]]
```

`volume` is optional. Bars with missing prices, or a high below the low, raise a
`ValueError`.

## Run an FX strategy

Subclass `Strategy` and implement `next()`, which runs once per bar. This one buys when
the close is above the high of the previous 24 bars:

```python
from backtestingfx import Backtest, Strategy

class Breakout(Strategy):
    def next(self):
        if self.index < 24 or self.has_positions:
            return
        price = self.data[-1].close
        if price > max(bar.high for bar in self.data[-25:-1]):
            self.buy(lot_size=0.1, stop_loss=price - 0.0030, take_profit=price + 0.0060)

bt = Backtest(df, Breakout, cash=10_000, spread=0.0001, commission=7)
stats = bt.run()
print(stats.num_trades, round(stats.total_return_pct, 2), round(stats.max_drawdown_pct, 2))
```

```text
25 -1.8 2.8
```

- `lot_size=0.1` is 10,000 units, because one lot is 100,000 units by default.
- `stop_loss` and `take_profit` are prices, not distances.
- `spread` is the full bid-ask width in price units. `0.0001` is one EURUSD pip.
- `commission` is charged per lot when a trade opens and again when it closes.
- Orders fill at the close of the current bar, and any open position is closed on the
  last bar.

## Read the results

`run()` returns a `Stats` object. `print(stats)` shows a summary, and each figure is an
attribute:

```python
trade = stats.trades[0]
print(trade.is_long, trade.lot_size, round(trade.pnl, 2))
print(len(stats.equity_curve))
```

```text
True 0.1 -32.4
2001
```

`equity_curve` has the starting balance followed by one value per bar.
[All result fields](https://github.com/KhizarImran/backtestingfx#stats).

With the `report` extra installed, write a report you can open in a browser:

```python
bt.plot("report.html", open_browser=False)
```

## Next

- [Choose between the FX and backtesting.py APIs](choosing-an-api.md)
- [Move a strategy from backtesting.py](from-backtesting-py.md)
- [Place limit, stop and bracket orders](orders.md)
- [Search for better parameters](optimization.md)
