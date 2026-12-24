//! Validated margin policy and immutable execution evidence.

#[cfg(feature = "python")]
use pyo3::{exceptions::PyValueError, prelude::*};
use std::fmt;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum MarginError {
    Leverage,
    MaintenanceRatio,
    ArithmeticOverflow,
    CommissionCallback,
}

impl fmt::Display for MarginError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(match self {
            Self::Leverage => "leverage must be finite and at least one",
            Self::MaintenanceRatio => {
                "maintenance_ratio must be finite and strictly between zero and one"
            }
            Self::ArithmeticOverflow => {
                "margin account calculation must remain finite (arithmetic overflow)"
            }
            Self::CommissionCallback => "commission callback failed",
        })
    }
}

impl std::error::Error for MarginError {}

#[cfg(feature = "python")]
impl From<MarginError> for PyErr {
    fn from(error: MarginError) -> Self {
        PyValueError::new_err(error.to_string())
    }
}

/// Broker policy for the backtesting.py-compatible unit-sized execution path.
#[derive(Debug, Clone, Copy)]
pub struct ReferenceBroker {
    pub margin: f64,
    /// Relative spread applied only to the entry price.
    pub spread: f64,
    pub fixed_commission: f64,
    pub relative_commission: f64,
    pub hedging: bool,
    pub exclusive_orders: bool,
}

impl Default for ReferenceBroker {
    fn default() -> Self {
        Self {
            margin: 1.0,
            spread: 0.0,
            fixed_commission: 0.0,
            relative_commission: 0.0,
            hedging: false,
            exclusive_orders: false,
        }
    }
}

impl ReferenceBroker {
    pub(crate) fn entry_price(self, price: f64, is_long: bool) -> f64 {
        let spread = self.spread.abs().copysign(if is_long { 1.0 } else { -1.0 });
        price * (1.0 + spread)
    }

    pub(crate) fn commission(self, units: f64, price: f64) -> f64 {
        self.fixed_commission + units * price * self.relative_commission
    }
}

python_fields! {
    #[pyclass(frozen, from_py_object)]
    #[derive(Debug, Clone)]
    /// Leverage and stop-out settings for ``Backtest(margin=...)``.
    ///
    /// ``leverage`` of 30 requires 1/30 of a position's value as margin. The account is
    /// liquidated, and stops trading, when equity falls to ``maintenance_ratio`` times the
    /// used margin.
    pub struct MarginConfig {
        /// Position value allowed per unit of margin. At least 1.
        leverage: f64 => pyo3(get),
        /// Fraction of used margin at which the account is stopped out, between 0 and 1.
        maintenance_ratio: f64 => pyo3(get),
        pub(crate) reference: Option<ReferenceBroker>,
    }
}

impl MarginConfig {
    pub fn new(leverage: f64, maintenance_ratio: f64) -> Result<Self, MarginError> {
        if !leverage.is_finite() || leverage < 1.0 {
            return Err(MarginError::Leverage);
        }
        if !maintenance_ratio.is_finite() || maintenance_ratio <= 0.0 || maintenance_ratio >= 1.0 {
            return Err(MarginError::MaintenanceRatio);
        }
        Ok(Self {
            leverage,
            maintenance_ratio,
            reference: None,
        })
    }

    pub(crate) fn required(&self, lots: f64, price: f64, contract: f64, conversion: f64) -> f64 {
        lots * contract * price * conversion / self.leverage
    }

    pub(crate) fn maintenance(&self, used_margin: f64) -> f64 {
        self.maintenance_ratio * used_margin
    }

    pub(crate) fn reference(policy: ReferenceBroker) -> Option<Self> {
        let leverage = policy.margin.recip();
        let valid = policy.margin > 0.0 && policy.margin <= 1.0 && leverage.is_finite()
            && policy.spread.abs() < 1.0
            && policy.fixed_commission.is_finite() && policy.fixed_commission >= 0.0
            && (-0.1..0.1).contains(&policy.relative_commission);
        valid.then_some(Self {
            leverage,
            maintenance_ratio: 0.0,
            reference: Some(policy),
        })
    }

    pub(crate) fn is_reference(&self) -> bool {
        self.reference.is_some()
    }

    pub(crate) fn buying_power(&self, equity: f64, used_margin: f64) -> f64 {
        (equity - used_margin).max(0.0) * self.leverage
    }
}

#[cfg(feature = "python")]
#[pymethods]
impl MarginConfig {
    #[new]
    #[pyo3(signature = (leverage, maintenance_ratio=0.5))]
    fn py_new(leverage: f64, maintenance_ratio: f64) -> PyResult<Self> {
        Ok(Self::new(leverage, maintenance_ratio)?)
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum RejectionReason {
    InsufficientMargin,
    AccountLiquidated,
    ArithmeticOverflow,
}

impl RejectionReason {
    pub fn as_str(self) -> &'static str {
        match self {
            Self::InsufficientMargin => "insufficient_margin",
            Self::AccountLiquidated => "account_liquidated",
            Self::ArithmeticOverflow => "arithmetic_overflow",
        }
    }
}

python_fields! {
    #[pyclass(frozen, from_py_object)]
    #[derive(Debug, Clone)]
    /// A refused order.
    pub struct OrderRejection {
        /// Timestamp of the bar on which it was refused.
        pub timestamp: i64 => pyo3(get),
        /// True for a buy, False for a sell.
        pub is_long: bool => pyo3(get),
        /// Lots requested.
        pub lot_size: f64 => pyo3(get),
        /// Midpoint price at the time.
        pub price: f64 => pyo3(get),
        pub reason: RejectionReason,
        /// Equity the account would have had, or None if not calculated.
        pub equity_after_entry: Option<f64> => pyo3(get),
        /// Margin the account would have needed, or None if not calculated.
        pub required_margin: Option<f64> => pyo3(get),
    }
}

#[cfg(feature = "python")]
#[pymethods]
impl OrderRejection {
    /// "insufficient_margin", "account_liquidated" or "arithmetic_overflow".
    #[getter(reason)]
    fn py_reason(&self) -> &'static str {
        self.reason.as_str()
    }
}

#[derive(Debug, Clone)]
pub enum OrderOutcome {
    Filled(u64),
    Queued,
    Rejected(OrderRejection),
}

#[cfg_attr(feature = "python", pyclass(frozen, from_py_object))]
#[derive(Debug, Clone)]
/// What happened to an order from ``Strategy.buy()`` or ``Strategy.sell()``.
pub struct OrderResult {
    pub outcome: OrderOutcome,
}

#[cfg(feature = "python")]
#[pymethods]
impl OrderResult {
    /// Whether the order filled immediately. False while ``pending``.
    #[getter]
    fn accepted(&self) -> bool {
        matches!(self.outcome, OrderOutcome::Filled(_))
    }

    /// Whether the order is waiting for the next bar.
    #[getter]
    fn pending(&self) -> bool {
        matches!(self.outcome, OrderOutcome::Queued)
    }

    /// The ``id`` of the new position, or None if it has not filled.
    #[getter]
    fn position_id(&self) -> Option<u64> {
        match &self.outcome {
            OrderOutcome::Filled(id) => Some(*id),
            OrderOutcome::Queued | OrderOutcome::Rejected(_) => None,
        }
    }

    /// Why the order was refused, or None.
    #[getter]
    fn reason(&self) -> Option<&'static str> {
        match &self.outcome {
            OrderOutcome::Filled(_) | OrderOutcome::Queued => None,
            OrderOutcome::Rejected(rejection) => Some(rejection.reason.as_str()),
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum LiquidationReason {
    MaintenanceMargin,
    NonpositiveEquity,
}

impl LiquidationReason {
    pub fn as_str(self) -> &'static str {
        match self {
            Self::MaintenanceMargin => "maintenance_margin",
            Self::NonpositiveEquity => "nonpositive_equity",
        }
    }
}

python_fields! {
    #[pyclass(frozen, from_py_object)]
    #[derive(Debug, Clone)]
    /// Details of a margin stop-out.
    pub struct Liquidation {
        /// Timestamp of the bar on which it happened.
        pub timestamp: i64 => pyo3(get),
        /// Midpoint price at which positions were closed.
        pub price: f64 => pyo3(get),
        pub reason: LiquidationReason,
        /// Equity that triggered it.
        pub equity_before: f64 => pyo3(get),
        /// Margin in use at the time.
        pub used_margin: f64 => pyo3(get),
        /// Number of positions closed.
        pub positions_closed: usize => pyo3(get),
        /// Balance afterwards. Can be negative.
        pub cash_after: f64 => pyo3(get),
    }
}

#[cfg(feature = "python")]
#[pymethods]
impl Liquidation {
    /// "maintenance_margin" or "nonpositive_equity".
    #[getter(reason)]
    fn py_reason(&self) -> &'static str {
        self.reason.as_str()
    }
}

#[derive(Debug, Clone, Default)]
pub(crate) enum RiskState {
    #[default]
    Disabled,
    Active(MarginConfig),
    Liquidated {
        config: MarginConfig,
        event: Liquidation,
    },
    Failed {
        config: MarginConfig,
        error: MarginError,
    },
}

impl RiskState {
    pub(crate) fn reference_policy(&self) -> Option<ReferenceBroker> {
        match self {
            Self::Active(config) | Self::Liquidated { config, .. } | Self::Failed { config, .. } => {
                config.reference
            }
            Self::Disabled => None,
        }
    }

    pub(crate) fn reference_margin(&self) -> Option<(&MarginConfig, ReferenceBroker)> {
        match self {
            Self::Active(config) => config.reference.map(|policy| (config, policy)),
            _ => None,
        }
    }

    pub(crate) fn config(&self) -> Option<MarginConfig> {
        match self {
            Self::Disabled => None,
            Self::Active(config)
            | Self::Liquidated { config, .. }
            | Self::Failed { config, .. } => Some(config.clone()),
        }
    }

    pub(crate) fn liquidation(&self) -> Option<&Liquidation> {
        match self {
            Self::Disabled | Self::Active(_) | Self::Failed { .. } => None,
            Self::Liquidated { event, .. } => Some(event),
        }
    }

    pub(crate) fn status(&self) -> &'static str {
        match self {
            Self::Disabled => "unrestricted",
            Self::Active(_) => "active",
            Self::Liquidated { .. } => "liquidated",
            Self::Failed { .. } => "failed",
        }
    }
}
