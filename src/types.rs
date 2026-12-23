#[cfg(feature = "python")]
use pyo3::prelude::*;

#[cfg_attr(feature = "python", pyclass(from_py_object, get_all))]
#[derive(Debug, Clone)]
pub struct Bar {
    // Initialises the interface for the bar
    pub timestamp: i64,
    pub open: f64,
    pub high: f64,
    pub low: f64,
    pub close: f64,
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
pub struct Position {
    // this is for the trading position
    pub id: u64,
    pub entry_order_id: Option<u64>,
    pub entry_price: f64,
    pub lot_size: f64,
    pub is_long: bool,
    pub entry_timestamp: i64,
    pub stop_loss: Option<f64>,
    pub take_profit: Option<f64>,
    /// Signed financing accrued on the remaining lots, already posted to cash.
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
pub struct Trade {
    // the actual trade
    pub position_id: u64,
    pub entry_order_id: Option<u64>,
    pub entry_price: f64,
    pub exit_price: f64,
    pub lot_size: f64,
    pub is_long: bool,
    pub pnl: f64,
    pub commission: f64,
    pub entry_timestamp: i64,
    pub exit_timestamp: i64,
    pub stop_loss: Option<f64>,
    pub take_profit: Option<f64>,
    /// Signed financing allocated to this close, included in net PnL.
    pub swap: f64,
}

/// One signed account-currency financing posting for a position at rollover.
#[cfg_attr(feature = "python", pyclass(from_py_object, get_all))]
#[derive(Debug, Clone)]
pub struct SwapCharge {
    pub position_id: u64,
    pub timestamp: i64,
    pub lot_size: f64,
    pub is_long: bool,
    pub multiplier: f64,
    pub amount: f64,
}
