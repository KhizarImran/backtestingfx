use crate::broker::Broker;
use crate::margin::{Liquidation, MarginConfig, OrderRejection, RiskState};
use crate::types::{Position, SwapCharge, Trade};
#[cfg(feature = "python")]
use pyo3::prelude::*;

python_fields! {
    #[pyclass]
    /// Results of a run, returned by ``Backtest.run()``. Print it for a summary.
    ///
    /// Money is in account currency and values ending in ``_pct`` are percentages.
    pub struct Stats {
        /// Starting balance.
        pub initial_cash: f64 => pyo3(get),
        /// Balance at the end, excluding open positions.
        pub final_cash: f64 => pyo3(get),
        /// Balance at the end, including open positions.
        pub final_equity: f64 => pyo3(get),
        /// Positions still open at the end.
        pub open_positions: Vec<Position> => pyo3(get),
        /// Return on the starting balance, as a percentage.
        pub total_return_pct: f64 => pyo3(get),
        /// Closed trades. Each partial close counts.
        pub num_trades: usize => pyo3(get),
        /// Trades with a net profit.
        pub num_wins: usize => pyo3(get),
        /// Percentage of trades with a net profit, or 0 without trades.
        pub win_rate_pct: f64 => pyo3(get),
        /// Average net profit or loss per trade.
        pub avg_pnl: f64 => pyo3(get),
        /// Largest net profit of a single trade.
        pub best_trade: f64 => pyo3(get),
        /// Largest net loss, or smallest profit, of a single trade.
        pub worst_trade: f64 => pyo3(get),
        /// Total profit divided by total loss. Infinite when no trade lost money.
        pub profit_factor: f64 => pyo3(get),
        /// Largest fall from a peak in equity, as a positive percentage.
        pub max_drawdown_pct: f64 => pyo3(get),
        /// Mean divided by standard deviation of returns per bar. Not annualized.
        pub sharpe_ratio: f64 => pyo3(get),
        /// Starting balance, then equity after each bar, so one longer than the data.
        pub equity_curve: Vec<f64> => pyo3(get),
        /// Closed trades, in the order they closed.
        pub trades: Vec<Trade> => pyo3(get),
        /// Total overnight financing. Negative is a cost.
        pub total_swap: f64 => pyo3(get),
        /// Each overnight financing payment.
        pub swap_charges: Vec<SwapCharge> => pyo3(get),
        /// Orders refused, for example for insufficient margin.
        pub order_rejections: Vec<OrderRejection> => pyo3(get),
        /// Bars on which ``backtestingfx.compat`` deferred a stop or target to a later bar.
        pub ambiguous_brackets: Vec<i64> => pyo3(get),
        risk: RiskState,
    }
}

fn sharpe_ratio(equity_curve: &[f64]) -> f64 {
    if equity_curve.len() < 2 || equity_curve.iter().any(|equity| *equity <= 0.0) {
        return 0.0;
    }
    let returns: Vec<f64> = equity_curve
        .windows(2)
        .map(|w| (w[1] - w[0]) / w[0])
        .collect();
    let mean = returns.iter().sum::<f64>() / returns.len() as f64;
    let variance = returns.iter().map(|r| (r - mean).powi(2)).sum::<f64>() / returns.len() as f64;
    if variance == 0.0 {
        return 0.0;
    }
    mean / variance.sqrt()
}

fn max_drawdown(equity_curve: &[f64]) -> f64 {
    let mut peak = f64::NEG_INFINITY;
    let mut max_dd = 0.0f64;

    for &equity in equity_curve {
        if equity > peak {
            peak = equity;
        }
        if peak > 0.0 {
            let dd = (peak - equity) / peak * 100.0;
            if dd > max_dd {
                max_dd = dd;
            }
        }
    }
    max_dd
}

impl Stats {
    pub fn margin(&self) -> Option<MarginConfig> {
        self.risk.config()
    }

    pub fn account_status(&self) -> &'static str {
        self.risk.status()
    }

    pub fn liquidation(&self) -> Option<Liquidation> {
        self.risk.liquidation().cloned()
    }
}

#[cfg(feature = "python")]
#[pymethods]
impl Stats {
    /// The margin settings used, or None.
    #[getter(margin)]
    fn py_margin(&self) -> Option<MarginConfig> {
        self.margin()
    }

    /// "unrestricted" without margin, otherwise "active", "liquidated" or "failed".
    #[getter(account_status)]
    fn py_account_status(&self) -> &'static str {
        self.account_status()
    }

    /// Details of the stop-out that ended trading, or None.
    #[getter(liquidation)]
    fn py_liquidation(&self) -> Option<Liquidation> {
        self.liquidation()
    }

    fn __repr__(&self) -> String {
        format!("{}", self)
    }
}

impl Stats {
    pub fn compute(broker: &Broker, equity_curve: &[f64]) -> Self {
        Self::compute_with_return_base(broker, equity_curve, broker.initial_cash)
    }

    pub(crate) fn compute_with_return_base(
        broker: &Broker,
        equity_curve: &[f64],
        return_base: f64,
    ) -> Self {
        let num_trades = broker.trade_history.len();
        let initial_cash = broker.initial_cash;
        let final_cash = broker.cash;
        let final_equity = equity_curve.last().copied().unwrap_or(final_cash);
        let total_return_pct = (final_equity - return_base) / return_base * 100.0;

        let num_wins = broker.trade_history.iter().filter(|t| t.pnl > 0.0).count();
        let win_rate_pct = if num_trades > 0 {
            num_wins as f64 / num_trades as f64 * 100.0
        } else {
            0.0
        };

        let avg_pnl = if num_trades > 0 {
            broker.trade_history.iter().map(|t| t.pnl).sum::<f64>() / num_trades as f64
        } else {
            0.0
        };

        let best_trade = broker
            .trade_history
            .iter()
            .map(|t| t.pnl)
            .fold(f64::NEG_INFINITY, f64::max);
        let worst_trade = broker
            .trade_history
            .iter()
            .map(|t| t.pnl)
            .fold(f64::INFINITY, f64::min);

        let gross_profit: f64 = broker
            .trade_history
            .iter()
            .filter(|t| t.pnl > 0.0)
            .map(|t| t.pnl)
            .sum();
        let gross_loss: f64 = broker
            .trade_history
            .iter()
            .filter(|t| t.pnl < 0.0)
            .map(|t| t.pnl.abs())
            .sum();
        let profit_factor = if gross_loss > 0.0 {
            gross_profit / gross_loss
        } else {
            f64::INFINITY
        };
        let max_drawdown_pct = max_drawdown(equity_curve);
        let sharpe_ratio = sharpe_ratio(equity_curve);

        Stats {
            initial_cash,
            final_cash,
            final_equity,
            open_positions: broker.positions.clone(),
            total_return_pct,
            num_trades,
            num_wins,
            win_rate_pct,
            avg_pnl,
            best_trade: if num_trades > 0 { best_trade } else { 0.0 },
            worst_trade: if num_trades > 0 { worst_trade } else { 0.0 },
            profit_factor,
            max_drawdown_pct,
            sharpe_ratio,
            equity_curve: equity_curve.to_vec(),
            trades: broker.trade_history.clone(),
            total_swap: broker.total_swap,
            swap_charges: broker.swap_charges.clone(),
            order_rejections: broker.order_rejections.clone(),
            ambiguous_brackets: broker.ambiguous_brackets.clone(),
            risk: broker.risk.clone(),
        }
    }
}

impl std::fmt::Display for Stats {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(
            f,
            "--- Backtest Results ---\n\
               Initial Cash:   {:.2}\n\
               Final Cash:     {:.2}\n\
               Total Return:   {:.2}%\n\
               Trades:         {}\n\
               Win Rate:       {:.1}%\n\
               Avg PnL:        {:.5}\n\
               Best Trade:     {:.5}\n\
               Worst Trade:    {:.5}\n\
               Profit Factor:  {:.2}\n\
               Max Drawdown:   {:.2}%\n\
               Swap Cash Flow: {:.2}\n\
               Sharpe Ratio:   {:.4} (unannualized)",
            self.initial_cash,
            self.final_cash,
            self.total_return_pct,
            self.num_trades,
            self.win_rate_pct,
            self.avg_pnl,
            self.best_trade,
            self.worst_trade,
            self.profit_factor,
            self.max_drawdown_pct,
            self.total_swap,
            self.sharpe_ratio
        )?;
        if self.risk.config().is_some() {
            write!(
                f,
                "\nAccount Status: {}\nRejected Orders: {}",
                self.risk.status(),
                self.order_rejections.len()
            )?;
        }
        Ok(())
    }
}
