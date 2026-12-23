# Compatibility policy

## Python and platforms

Package metadata declares Python >=3.9. CPython is the intended interpreter;
PyPy support is not currently verified. pandas and numpy are required.
HTML reporting additionally requires Plotly >=5 through the `report` extra.

| Area | Current coverage |
| --- | --- |
| Functional CI | Ubuntu, CPython 3.12; Rust checks and installed-package Python tests |
| Linux release wheel targets | x86_64 and aarch64, with manylinux selected by maturin |
| macOS release wheel targets | Intel x86_64 and Apple Silicon aarch64 |
| Windows release wheel target | x64 |
| Source distributions | Built by the release workflow; require Rust and a native compiler to install |

These wheel targets describe the configured release workflow, not a guarantee
that every Python version has a published wheel or has passed functional tests.
The extension does not currently use abi3, so wheel compatibility depends on
the interpreter and platform tags. The wheel jobs discover available
interpreters. Windows also builds Python 3.10 explicitly. Check the artifacts
for your interpreter before relying on wheel availability.

If pip falls back to a source build, install a current stable Rust toolchain
and your platform's compiler/linker, then retry installation. Contributor
setup is in [CONTRIBUTING.md](CONTRIBUTING.md). Broader wheel verification and
functional coverage are tracked in issues
[#35](https://github.com/KhizarImran/backtestingfx/issues/35) and
[#36](https://github.com/KhizarImran/backtestingfx/issues/36).

## Public API and stability

The project is pre-1.0. Public Python imports from `backtestingfx`, documented
strategy methods/properties, result fields, and documented execution assumptions
are the compatibility surface. Underscore-prefixed members and internal Rust
implementation details may change; existing examples using private strategy
members do not make those members stable.

Before 1.0, intentional incompatible API changes belong in a minor release
with a changelog entry and migration instructions. Patch releases should
preserve API signatures, but correctness fixes can change simulated fills,
PnL, equity, and statistics. Such changes must identify the previous and new
behavior and any migration required. After 1.0, intentional incompatible public
API changes require a major release.

Where practical, deprecated Python APIs emit `DeprecationWarning` and remain
available for at least one minor release before removal. Document the
replacement and planned removal version. A correctness fix that cannot retain
the old behavior safely may be made without a deprecation period, with an
explicit explanation and migration notes.

Changes to the minimum Python version or supported platform targets must be
announced in the changelog and this policy. Before 1.0 they belong in a minor
release; after 1.0 they require a major release.

## Strategy compatibility

The reference is backtesting.py **0.6.6**, commit
`9c2b8e1c99f3a860883222ba8d6d5b5cac3a932d`. Install the `test` extra to run
the comparisons against the pinned package.

For a strategy within the coverage below, change the imports to
`from backtestingfx.compat import Backtest, Strategy` and keep the strategy
class body. You can keep using helpers from your installed `backtesting.lib`,
such as `crossover`, or import the compatible helpers from `backtestingfx.lib`.
The `backtestingfx.compat` and `backtestingfx.lib` modules do not require a
backtesting.py installation.

### API reference

```python
from backtestingfx.compat import Backtest, Strategy

backtest = Backtest(data, MyStrategy, cash=10_000, finalize_trades=True)
result = backtest.run(window=20)
best = backtest.optimize(window=[10, 20], maximize="Equity Final [$]")
```

`MyStrategy` subclasses `Strategy`. Declare each run or grid parameter as
a class attribute. Call `self.I(fn, ...)` in `init()` and assign the
returned array to an instance attribute so `next()` sees only data through
the current bar. Non-scatter indicator warmup delays the first callback.

Use `buy(size=...)` and `sell(size=...)` with positive whole units or a
fraction of buying power between zero and one. Omitting size requests
just under 100% of buying power. The broker resolves fractions when an order fills
and accepts a `margin` ratio in `(0, 1]`.
Pass a commission rate, a `(fixed, relative)` pair, or
`commission(signed_size, price)` returning a finite fee in account currency.
Short sizes are negative, and the affordability check receives the requested
size, which may be a fraction. Exceptions raised by the callable propagate
to the caller of `run()`.
Market entries and explicit closes fill on the next open by default, or the
previous close with `trade_on_close=True`. Use
`self.position.close()` or `trade.close(portion=...)` to queue exits.
`Order` exposes the submitted signed size and direction. `Position`
exposes current aggregate size and unrealized profit or loss. Each
`Trade` in `self.trades` exposes size, entry price, bar, time, and
unrealized profit or loss.
`self.orders` lists live entries, explicit closes, and stop-loss/take-profit
orders in queue order. Exit orders expose `parent_trade`; `is_contingent`
distinguishes bracket orders from explicit closes. Canceling a bracket also
clears its matching `trade.sl` or `trade.tp`. A partial close resizes the
surviving bracket orders, and a full close removes them.

`run()` returns backtesting.py-style summary metrics, `_strategy`, `_trades`,
and `_equity_curve`. The tables preserve input labels and include indicator
values at entries and exits. Trade sizes use integer units and prices use
floats; the reference sometimes uses other numeric dtypes after partial
closes or insolvency. `optimize()` supports grid constraints, callable
objectives, seeded sampling, and optional heatmaps. Install
`backtestingfx[sambo]` (Python 3.10+) for `method="sambo"`, which searches
between the smallest and largest value of each numeric parameter and can
return the raw result with `return_optimization=True`.

### Coverage matrix

| Area | Implemented | Follow-up |
| --- | --- | --- |
| Classes and imports | `backtestingfx.compat.Backtest`, `Strategy`, `Order`, `Position`, `Trade` | [#21](https://github.com/KhizarImran/backtestingfx/issues/21), [#25](https://github.com/KhizarImran/backtestingfx/issues/25) |
| Data | OHLCV and custom column arrays, with the exact prepared pandas index | [Reference input](REFERENCE_INPUT.md#strategy-and-result-labels) |
| Indicators | Numeric arrays, callback slicing, indicator names, and warmup | [#20](https://github.com/KhizarImran/backtestingfx/issues/20) for the full indicator contract |
| Orders | Whole-unit and buying-power sizing; market, limit, stop and stop-limit entries; live entry and exit inspection and cancellation; mutable SL/TP; tagged and closed trades; optional finalization | Intrabar ambiguity warnings are emitted after the run. |
| Broker | Margin ratio, fill-time affordability, insolvency, FIFO netting, hedging, exclusive orders, entry spread, and numeric, `(fixed, relative)`, or callable commissions | Affordability warnings are emitted after the run. |
| Results and optimization | Trade and equity tables, summary metrics, `backtestingfx.lib.compute_stats`, sampled or exhaustive grids, and seeded SAMBO search | Grid runs use forked worker processes on Linux and are sequential elsewhere. SAMBO needs the `sambo` extra and Python 3.10+. |
| Plotting and helpers | `backtestingfx.lib` provides crossover and quantile helpers, `SignalStrategy`, `TrailingStrategy`, `FractionalBacktest`, and `MultiBacktest` | [#29](https://github.com/KhizarImran/backtestingfx/issues/29) and [#67](https://github.com/KhizarImran/backtestingfx/issues/67) for plotting and additional helpers. Multi-dataset runs use the same workers as grids. |

The top-level `backtestingfx` API provides FX lot sizing, quote conversion,
swaps, and configurable maintenance margin. Its `data_mode="reference"`
option changes how it reads data. Use `backtestingfx.compat` for the
strategy API described above.

## Reproducibility

Pin the library and dependency versions for reproducible research. Record data
source, instrument, timeframe, timezone, sizing, spread, commission, and
conversion assumptions. Read [CHANGELOG.md](CHANGELOG.md) before upgrading:
unchanged strategy code can produce different results after a modeling fix.
The full bid–ask spread correction in Unreleased is one such example.

With optional swaps enabled, also record signed long/short rates, the rollover
timezone and time, weekday weights, and date overrides. Timezone rules come
from the `chrono-tz` database embedded in the build. Pin the package and native
dependency versions when reproducing historical rollover results. See
[SWAPS.md](SWAPS.md) for calendar behavior.

This policy describes project expectations; the current tests and published
artifacts establish the coverage actually verified for each release.
