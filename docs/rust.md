# Using the Rust crate

The engine behind the Python package is also a Rust crate. It does not need Python.

## Add the dependency

The crate is not on crates.io yet, so depend on the repository:

```toml
[dependencies]
backtestingfx = { git = "https://github.com/KhizarImran/backtestingfx" }
```

## Write and run a strategy

Implement `Strategy::next`, which receives each bar and the broker. This strategy buys
when the close is above the high of the previous 24 bars. It reads `data/EURUSD_1H.csv`
from the repository.

```rust
use backtestingfx::broker::Broker;
use backtestingfx::data::load_csv;
use backtestingfx::engine::Engine;
use backtestingfx::strategy::Strategy;
use backtestingfx::types::Bar;

struct Breakout {
    highs: Vec<f64>,
}

impl Strategy for Breakout {
    fn next(&mut self, bar: &Bar, broker: &mut Broker) {
        if self.highs.len() >= 24 && broker.positions().is_empty() {
            let recent = &self.highs[self.highs.len() - 24..];
            if recent.iter().all(|high| bar.close > *high) {
                let stop_loss = Some(bar.close - 0.0030);
                let take_profit = Some(bar.close + 0.0060);
                broker.buy(bar.close, 0.1, bar.timestamp, stop_loss, take_profit);
            }
        }
        self.highs.push(bar.high);
    }
}

fn main() -> Result<(), Box<dyn std::error::Error>> {
    let data = load_csv("data/EURUSD_1H.csv")?;
    // data, cash, commission per lot, spread, contract size, quote-to-account rate
    let mut engine = Engine::new(data, 10_000.0, 7.0, 0.0001, 100_000.0, 1.0);
    let stats = engine.run(&mut Breakout { highs: Vec::new() })?;
    assert_eq!(stats.num_trades, 25);
    println!("{stats}");
    Ok(())
}
```

It makes the same 25 trades as the Python version in
[Getting started](getting-started.md#run-an-fx-strategy).

- Prices, spread, commission and lots mean the same as in the
  [FX API](choosing-an-api.md).
- `run()` starts with a fresh account each time. Your strategy struct keeps its fields, so
  create a new one for each run or reset it in `Strategy::init`.
- `Engine::new` does not check the bars. `load_csv` does, and `Engine::try_new` checks
  bars you build yourself.

## More from Rust

- [Leverage and stop-outs](https://github.com/KhizarImran/backtestingfx/blob/main/MARGINS.md#native-rust-and-direct-engines)
- [Overnight swaps](https://github.com/KhizarImran/backtestingfx/blob/main/SWAPS.md#native-execution-and-optimization)
- [Loading CSV files](https://github.com/KhizarImran/backtestingfx/blob/main/MARKET_DATA.md#native-rust-and-csv-input)
- `backtestingfx::optimise::run_signal_grid` runs signal grids on several threads.
