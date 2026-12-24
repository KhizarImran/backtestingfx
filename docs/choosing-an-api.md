# Choosing an API

backtestingfx has two APIs. Both export classes named `Backtest` and `Strategy`, and the
two sets cannot be mixed.

| | FX API | backtesting.py API |
| --- | --- | --- |
| Import from | `backtestingfx` | `backtestingfx.compat` |
| Use it for | Lots, swaps, stop-outs, currency conversion | Strategies written for backtesting.py; limit and stop orders |
| Order size | `lot_size=0.1`, in lots | `size=1000` in units, or `size=0.5` for half of buying power |
| Stop and target | `stop_loss=`, `take_profit=` | `sl=`, `tp=` |
| Market orders fill at | The current bar's close | The next bar's open |
| Opposite orders | Open a separate position | Close existing trades first, unless `hedging=True` |
| `spread` | Price units: `0.0001` is one EURUSD pip | Fraction of price: `0.0001` is 0.01% |
| `commission` | Money per lot, on entry and exit | Fraction of trade value, on entry and exit |
| Open trades at the end | Closed on the last bar | Left out of the results unless `finalize_trades=True` |
| Column names | `open`, `high`, `low`, `close` in any letter case | Exactly `Open`, `High`, `Low`, `Close` |
| Current close | `self.data[-1].close` | `self.data.Close[-1]` |
| Results | `Stats` object: `stats.total_return_pct` | pandas Series: `stats["Return [%]"]` |
| `optimize()` takes | A function that returns target lots per bar | Values for the strategy's class attributes |

`backtestingfx.lib` has helpers for the backtesting.py API only.

## The same trade in both

Both strategies buy 1,000 units on the third bar and hold them to the end.

```python
import pandas as pd

URL = "https://raw.githubusercontent.com/KhizarImran/backtestingfx/main/data/EURUSD_1H.csv"
df = pd.read_csv(URL)
df.index = pd.to_datetime(df.pop("timestamp"), utc=True)
```

FX API:

```python
from backtestingfx import Backtest, Strategy

class BuyOnce(Strategy):
    def next(self):
        if self.index == 2:
            self.buy(lot_size=0.01)

trade = Backtest(df, BuyOnce).run().trades[0]
print(trade.entry_price, df["close"].iloc[2])
```

```text
1.18125 1.18125
```

backtesting.py API:

```python
from backtestingfx.compat import Backtest, Strategy

class BuyOnce(Strategy):
    def next(self):
        if len(self.data) == 3:
            self.buy(size=1000)

data = df.rename(columns=str.capitalize)
trades = Backtest(data, BuyOnce, finalize_trades=True).run()["_trades"]
print(trades["EntryPrice"].iloc[0], data["Open"].iloc[3])
```

```text
1.18126 1.18126
```

The first fills at the close of bar 2. The second fills at the open of bar 3.

## Errors from mixing them

| Error | Cause |
| --- | --- |
| `Strategy.buy() got an unexpected keyword argument 'size'` | `size` used in the FX API. Use `lot_size`. |
| `Strategy.buy() got an unexpected keyword argument 'lot_size'` | `lot_size` used in the backtesting.py API. Use `size`. |
| `strategy must be a backtestingfx.compat.Strategy subclass` | A strategy from `backtestingfx` or `backtesting` passed to `backtestingfx.compat.Backtest`. |
| `reference data must contain 'Open', 'High', 'Low', and 'Close' columns` | Lowercase columns in the backtesting.py API. Use `df.rename(columns=str.capitalize)`. |
