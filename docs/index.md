# backtestingfx

backtestingfx is an open-source engine for testing trading strategies on
historical price data. The simulation runs in Rust. Write strategies in
Python or use the engine directly from a Rust project.

- **Trading FX?** The FX API supports lot sizing, bid-ask spread, overnight
  swaps, margin, and currency conversion. [Run your first FX backtest](getting-started.md).
- **Already using backtesting.py?** The compatibility API runs supported
  strategies with a change of imports. [See what carries over](from-backtesting-py.md).
- **Using Rust?** [Run a backtest from the Rust crate](rust.md).

## Install for Python

```bash
pip install backtestingfx
```

Requires Python 3.9 or later. The [getting started guide](getting-started.md)
runs a breakout strategy on hourly EURUSD data and explains the results.

## Guides

- [Choose an API](choosing-an-api.md)
- [Work with orders, stops, and targets](orders.md)
- [Search strategy parameters](optimization.md)
- [Use strategy helpers](helpers.md)

[PyPI](https://pypi.org/project/backtestingfx/) ·
[Benchmarks](https://github.com/KhizarImran/backtestingfx/blob/main/examples/benchmark.md) ·
[Context7](https://context7.com/khizarimran/backtestingfx)
