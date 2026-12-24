# Changelog

## [Unreleased]

## [0.4.1] - 2026-12-24

### Added
- Descriptions and type hints for the whole public Python API, shown by `help()`,
  editors, and type checkers. `Position` can be imported from `backtestingfx`.
- Guides in `docs/` for getting started, choosing an API, moving from backtesting.py,
  orders, optimization, strategy helpers, and Rust. Tests run their examples and the
  README's. Each example includes its own imports.
- `context7.json`, which selects the pages [Context7](https://context7.com) indexes.

### Fixed
- The README's backtesting.py example loads its dates as dates, so annualized
  results are no longer missing.
- `MultiBacktest.run()` no longer fails on Linux when the strategy class is defined
  inside a function or `commission` is a lambda. Strategy grids accept functions as
  parameter values.

## [0.4.0] - 2026-12-23

### Added
- `backtestingfx.compat` runs backtesting.py 0.6.6 strategy classes on the Rust
  engine by changing the import. See the [coverage matrix](COMPATIBILITY.md#strategy-compatibility).
- Strategies can read custom input columns by name.
- The Cargo crate builds without Python.
- `backtestingfx.compat` supports buying-power sizing, leverage, FIFO netting,
  hedging, exclusive orders, entry spread, and numeric or callable commissions.
- Added pending market, limit, stop and stop-limit orders, cancellation of
  live entry and exit orders, adjustable trade stops and targets, and trade tags.
- Added reference-style trade and equity tables, summary statistics, and
  grid optimization with constraints, sampled search, and heatmaps.
- Added SAMBO (SCE-UA) optimization through the `sambo` extra.
- Added Python strategy helpers, fractional-asset and multi-dataset backtests,
  and a native Rust signal-grid API.
- Benchmarks against backtesting.py, backtrader, and vectorbt.

### Migration
- Rust code imports `backtestingfx` instead of `_backtestingfx`. Python imports
  are unchanged.
- The public Rust structs `Position`, `Trade`, and `Stats` have new fields, so
  code that builds them with struct literals needs updating.

## [0.3.0] - 2026-11-19

### Added
- Reference strategy data exposes case-sensitive OHLCV NumPy views, pandas
  accessors, and pip size. Each callback sees only its visible prefix.
- Opt-in queued market execution through `trade_on_close` and `finalize_trades`.
  Python strategies, native strategies, and signal runs share next-open or
  previous-close fills and final-bar processing. Results expose open positions
  and marked final equity. The queued timeline follows backtesting.py 0.6.6
  with FX sizing and costs. See [queued market execution](README.md#queued-market-execution).
- Optional `data_mode="reference"` for backtesting.py 0.6.6 DataFrame input:
  periods, duplicate labels, exact timestamps, aligned features, indexed equity
  and event views, and reports that retain source labels. The default FX input
  policy and order API remain unchanged. Reference mode rejects calendar swaps.
  See [REFERENCE_INPUT.md](REFERENCE_INPUT.md) for scope and remaining API work.
- Required CI input-conformance fixtures against `backtesting==0.6.6` through
  the `test` extra.
- Optional immutable `MarginConfig`, current-price gross used/free margin,
  cost-aware entry checks, returned `OrderResult` values, durable rejection
  records, and full-book liquidation with terminal account status. Python,
  native, and signal execution share the policy; margin defaults to disabled.
- Margin configuration and stopout evidence in HTML reports, plus a
  [margin guide](MARGINS.md) and hand-calculated examples.
- Explicit Python `timestamp_unit` and native CSV `TimestampUnit` options for
  numeric epoch input. Naive datetimes mean UTC; offsets normalize to UTC.
- Optional `SwapConfig` for signed long/short overnight financing in account
  currency per lot. Configure local rollover time, IANA timezone, weekday weights,
  and holiday date overrides. Swaps are disabled by default.
- Separate position/trade financing, total swap cash flow, dated posting records,
  and HTML report financing details. Native, Python, and signal runs share the
  rollover policy and reconcile partial-close financing without charging twice.
- Constant-time Python `Strategy` and `Broker` properties `has_positions` and
  `position_count`, avoiding position-list copies for presence and count checks.
- A callback benchmark with separate conversion, engine construction,
  initialization, and simulation timings, native and Python no-op baselines,
  indicator and position-access workloads, correctness checks, and peak RSS.
- Documented and regression-tested the stop-first intrabar SL/TP policy,
  inclusive touches and next-bar checks for new entries.
- Contributor setup and validation guidance, bug/feature issue templates, an
  API/platform compatibility policy, and a prioritized FX roadmap.

### Fixed
- Nonpositive-equity histories return zero Sharpe instead of dividing by zero
  or computing percentage returns on debt.
- Timestamp conversion floors to exact whole seconds, including before 1970,
  without floating-point rounding or row promotion of integer timestamps.
  Reports use the same saved seconds as the engine and financing ledger.
- Default FX market-data boundaries reject nonfinite/nonpositive OHLC values, inconsistent
  candle ranges, negative/nonfinite volume, and duplicate or backwards timestamps
  after conversion to whole seconds. Python errors identify the bar and field;
  empty inputs remain valid. Optimization checks data before calling signals.
- Native CSV loading resolves columns by case-insensitive name, defaults missing
  volume to zero, and returns typed errors instead of panicking. Checked native
  `Bar::try_new`, `Engine::try_new`, and `data::validate_bars` are also available.
- Pandas input uses bulk typed buffers to construct native bars, removing
  per-row Series and temporary Python Bar allocation from numeric DatetimeIndex
  ingestion. Initialization history avoids an intermediate native copy. Preserve
  independent runs, report snapshots, and Bar identity. Timestamp policy is
  explicit as described above.
  See the ingestion benchmark for measured setup and total-runtime improvements.
- Python strategy dispatch reuses the Python method-name string for `next`,
  while preserving per-bar method lookup, distinct Bar objects, and exceptions.
- The existing cross-library comparison and benchmark now use matched fixed-unit
  next-open strategies, verify trades and full equity curves, and report setup,
  simulation, and total timings separately. Spread is zero; commission is matched.
- Python constructors reject nonfinite or out-of-range broker settings. Order,
  partial-close, stop-update, closing-price, and equity-price inputs are checked
  before account mutation. Finite nonpositive partial sizes remain no-ops.
- Optimization rejects malformed or nonfinite signals, including direct
  `run_grid()` calls. Native SMA calls reject invalid sizes and windows before
  simulation rather than risking a Rust panic.
- SL/TP processing checks the midpoint open first: crossed stops fill at the
  adverse open, while crossed targets receive the favorable open, before any
  later range touches. Exit spread, commission, and conversion still apply.
  Bars that open inside both levels retain stop-first intrabar behavior.
- Batch stop-loss/take-profit processing uses a single linear pass, preserving
  survivor and trade order, fills, and accounting when many positions exit together.
- Native engine runs reset cash, positions, trade history, and position IDs before
  each independent simulation, including repeated `run_native_sma()` calls.
- `spread` now means the full bid–ask width around midpoint OHLC prices. Each
  fill applies half the width, so a one-pip EURUSD spread costs $10 per standard
  lot on a flat round trip, before commission, instead of $20.
- Open equity uses the bid/ask price available to close each position and includes
  the exit-side spread (future exit commission is still charged only at closing).

### Migration
- Strategy and Broker `buy`/`sell` return `OrderResult` instead of `None`.
  Native `Engine::run` and `run_with_swap` return
  `Result<Stats, SimulationError>`, and native broker close methods and
  `check_sl_tp` return `Result<(), MarginError>`. Handle results with `?` or a
  match. Margin checks
  require an explicit `MarginConfig`. A stopout halts further callbacks, retains
  real negative cash, and preserves the full equity timeline. See [MARGINS.md](MARGINS.md).
- Numeric timestamp columns now require `timestamp_unit="s"`, `"ms"`, `"us"`, or
  `"ns"`. Use `"ns"` for the previous implicit pandas units. Fractional dates
  floor instead of rounding and truncating; rerun affected backtests and resolve
  collisions at whole-second precision. Native numeric CSV uses signed integers
  with `load_csv_with_timestamp_unit`. See [timestamp rules](MARKET_DATA.md#timestamp-sources-and-ordering).
- Malformed candles and duplicate/reversed whole-second timestamps now raise
  errors, including repeated timestamps previously accepted with swaps enabled.
  Resolve subsecond collisions explicitly before simulation. Native `load_csv`
  now returns `Result<Vec<Bar>, DataError>`; handle it with `?` or an explicit
  match. See [MARKET_DATA.md](MARKET_DATA.md) for the complete input policy.
- Python cash, contract size, conversion rate, opening sizes, prices, and supplied
  SL/TP levels must be positive and finite; spread and commission must be finite
  and nonnegative. Invalid numeric inputs now raise `ValueError`. Signal arrays
  must be one-dimensional, finite, and contain one target per bar. See README
  numeric input validation for partial-close and native SMA rules.
- Gap-bar SL/TP fills now use the opening price instead of the configured level.
  An opening target also takes precedence over a later stop touch. Rerun affected
  backtests: PnL, equity, and strategy decisions can change; there is no legacy
  gap-fill option. See README execution policy for long/short examples.
- Double the previous `spread` input to preserve pre-change fills and completed
  trade PnL. Equity curves can still differ because marking now includes exit
  spread. SL/TP levels remain midpoint levels. See README price conventions.

## [0.2.0] - 2026-08-30

First release to reach PyPI since 0.1.1 — the `v0.1.2` tag predated the release
workflow, so 0.1.2 was tagged but never published. Everything listed under 0.1.2
below ships here too.

### Added
- `Strategy.update_sl(id, stop_loss)` — move the stop on an open position in place,
  so a trailing stop doesn't pay spread and commission to close and reopen
- `Strategy.close_partial(id, lot_size)` — scale out of a position, leaving the
  remainder open under the same id

### Changed
- `Broker` closes positions through one internal `settle` helper instead of four
  copies of the same PnL and commission arithmetic

## [0.1.2] - 2026-08-13

### Added
- `Backtest.optimize()` — parallel grid search over a vectorised signal function.
  Simulations run on native threads with the GIL released (`src/optimise.rs`);
  157x faster than looping `run()` over the same grid.
- `strategy_class` is now optional, so `Backtest(df, cash=...)` works for optimization
- Standalone HTML reports (`Backtest.plot()`) and `examples/html_report.py`
- Three-way speed benchmark against backtesting.py (`examples/benchmark.py`)
- Sample EURUSD hourly data is now in the repo, so the examples run on a fresh clone

### Fixed
- Data access inside `next()` is O(1) per bar instead of O(n) — ~2.6x faster

### Changed
- `numpy` is now a direct dependency (it was already pulled in by pandas)
- CI runs `cargo clippy -- -D warnings` in place of `cargo check`

## [0.1.1] - 2026-07-05

### Added
- `self.data`, `self.index`, `self.cash`, `self.equity` properties on Strategy
- Sharpe ratio in Stats output (unannualized)
- `__repr__` on Position — readable output when printing positions
- DataFrame column validation with clear error message

### Fixed
- Trade PnL in history now stores net PnL (after exit commission) — per-trade stats were slightly optimistic
- `Position` pyclass uses `from_py_object` to fix PyO3 deprecation warning
- Removed dead `AttributeError` swallow in engine.rs

### Examples
- Added `examples/sma_cross.py` — SMA 10/50 crossover on EURUSD hourly data
- Added `examples/compare_bt.py` — side-by-side comparison against backtesting.py

## [0.1.0] - 2026-06-21

### Added
- Event-driven backtesting engine on OHLCV bar data
- Simulated broker with buy, sell, close_all, close_position
- Per-position stop loss and take profit
- Realistic FX lot sizing (0.01 / 0.10 / 1.00) with contract_size and quote_to_account conversion
- Full trade history with PnL per trade
- Stats: return, win rate, avg PnL, best/worst trade, profit factor, max drawdown
- Python API — inherit Strategy, run Backtest
- PyO3 Rust extension with Python wrapper
