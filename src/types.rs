#[cfg(feature = "python")]
use pyo3::prelude::*;

#[cfg_attr(feature = "python", pyclass(from_py_object, get_all))]
#[derive(Debug, Clone)]
/// One OHLCV bar. Prices are midpoints.
pub struct Bar {
    /// Start of the bar in Unix seconds, UTC. A row number with ``data_mode="reference"``.
    pub timestamp: i64,
    /// Opening price.
    pub open: f64,
    /// Highest price.
    pub high: f64,
    /// Lowest price.
    pub low: f64,
    /// Closing price.
    pub close: f64,
    /// Volume, or 0 if the data had none.
    pub volume: f64,
}

impl Bar {
    pub fn new(timestamp: i64, open: f64, high: f64, low: f64, close: f64, volume: f64) -> Self {
        Bar {
            timestamp,
            open,
            high,
            low,
            close,
            volume,
        }
    }

    pub fn try_new(timestamp: i64, open: f64, high: f64, low: f64, close: f64, volume: f64)
        -> Result<Self, crate::data::DataError> {
        let bar = Self::new(timestamp, open, high, low, close, volume);
        crate::data::validate_bar(&bar, 0)?;
        Ok(bar)
    }
}

#[cfg(feature = "python")]
#[pymethods]
impl Bar {
    #[new]
    fn py_new(timestamp: i64, open: f64, high: f64, low: f64, close: f64, volume: f64) -> PyResult<Self> {
        Ok(Self::try_new(timestamp, open, high, low, close, volume)?)
    }
}

#[cfg_attr(feature = "python", pyclass(from_py_object, get_all))]
#[derive(Debug, Clone)]
/// A snapshot of an open position. It does not update; read ``Strategy.positions`` again.
pub struct Position {
    /// Identifier for ``close_position()``, ``close_partial()`` and ``update_sl()``.
    pub id: u64,
    /// Internal order identifier, used by ``backtestingfx.compat``.
    pub entry_order_id: Option<u64>,
    /// Fill price, including half the spread.
    pub entry_price: f64,
    /// Lots still open. Always positive; see ``is_long``.
    pub lot_size: f64,
    /// True for long, False for short.
    pub is_long: bool,
    /// Timestamp of the bar on which it opened.
    pub entry_timestamp: i64,
    /// Stop-loss price, or None.
    pub stop_loss: Option<f64>,
    /// Take-profit price, or None.
    pub take_profit: Option<f64>,
    /// Overnight financing so far on the open lots, already included in cash.
    pub swap: f64,
}

#[cfg(feature = "python")]
#[pymethods]
impl Position {
    fn __repr__(&self) -> String {
        format!(
            "Position(id={}, {} {:.2} lots @ {:.5})",
            self.id,
            if self.is_long { "LONG" } else { "SHORT" },
            self.lot_size,
            self.entry_price,
        )
    }
}

#[cfg_attr(feature = "python", pyclass(from_py_object, get_all))]
#[derive(Debug, Clone)]
/// A closed trade. Each partial close is recorded as its own trade.
pub struct Trade {
    /// The ``id`` of the position it closed.
    pub position_id: u64,
    /// Internal order identifier, used by ``backtestingfx.compat``.
    pub entry_order_id: Option<u64>,
    /// Entry fill price, including half the spread.
    pub entry_price: f64,
    /// Exit fill price, including half the spread.
    pub exit_price: f64,
    /// Lots closed. Always positive; see ``is_long``.
    pub lot_size: f64,
    /// True for long, False for short.
    pub is_long: bool,
    /// Net profit or loss in account currency, after commission and swap.
    pub pnl: f64,
    /// Entry and exit commission for the closed lots.
    pub commission: f64,
    /// Timestamp of the entry bar.
    pub entry_timestamp: i64,
    /// Timestamp of the exit bar.
    pub exit_timestamp: i64,
    /// Stop-loss price at the close, or None. Not kept for partial closes.
    pub stop_loss: Option<f64>,
    /// Take-profit price at the close, or None. Not kept for partial closes.
    pub take_profit: Option<f64>,
    /// Overnight financing for the closed lots, already included in ``pnl``.
    pub swap: f64,
}

#[cfg_attr(feature = "python", pyclass(from_py_object, get_all))]
#[derive(Debug, Clone)]
/// One overnight financing payment on a position.
pub struct SwapCharge {
    /// The ``id`` of the position.
    pub position_id: u64,
    /// Rollover time in Unix seconds, UTC.
    pub timestamp: i64,
    /// Lots open at rollover.
    pub lot_size: f64,
    /// True for long, False for short.
    pub is_long: bool,
    /// Days charged, such as 3 on a triple-swap day.
    pub multiplier: f64,
    /// Account currency paid. Negative is a charge.
    pub amount: f64,
}
