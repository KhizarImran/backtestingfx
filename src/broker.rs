use crate::execution::ReferenceOrder;
use crate::margin::{
    Liquidation, LiquidationReason, MarginConfig, MarginError, OrderOutcome, OrderRejection,
    OrderResult, ReferenceBroker, RejectionReason, RiskState,
};
use crate::swap::SwapError;
use crate::types::{Bar, Position, SwapCharge, Trade};
use std::collections::VecDeque;
#[cfg(feature = "python")]
use {
    crate::validation,
    pyo3::{exceptions::PyValueError, prelude::*},
    std::sync::{Arc, Mutex},
};

struct Entry {
    order_id: Option<u64>,
    is_long: bool,
    price: f64,
    lot_size: f64,
    timestamp: i64,
    stop_loss: Option<f64>,
    take_profit: Option<f64>,
}

enum MarketOrder {
    Entry(Entry),
    Pending { id: u64, order: ReferenceOrder },
    Exit { id: u64, position_id: u64, kind: ExitOrder },
}

enum ExitOrder {
    Close(CloseSize),
    Bracket(Bracket),
}

impl MarketOrder {
    fn exit(next_id: &mut u64, position_id: u64, kind: ExitOrder) -> Self {
        let id = *next_id;
        *next_id += 1;
        Self::Exit { id, position_id, kind }
    }

    fn id(&self) -> Option<u64> {
        match self {
            Self::Pending { id, .. } | Self::Exit { id, .. } => Some(*id),
            Self::Entry(_) => None,
        }
    }
}

impl ExitOrder {
    fn queue_bracket(
        orders: &mut VecDeque<MarketOrder>,
        next_id: &mut u64,
        position_id: u64,
        bracket: Bracket,
    ) {
        let stop = bracket == Bracket::Stop;
        let order = MarketOrder::exit(next_id, position_id, Self::Bracket(bracket));
        if stop {
            orders.push_front(order);
        } else {
            orders.push_back(order);
        }
    }
}

enum CloseSize {
    Full,
    Partial(f64),
}

#[derive(PartialEq, Eq)]
enum Bracket {
    Stop,
    Target,
}

impl Bracket {
    fn fill(&self, position: &Position, bar: &Bar) -> Option<f64> {
        match (self, position.is_long) {
            (Self::Stop, true) => position
                .stop_loss
                .filter(|level| bar.low <= *level)
                .map(|level| bar.open.min(level)),
            (Self::Stop, false) => position
                .stop_loss
                .filter(|level| bar.high >= *level)
                .map(|level| bar.open.max(level)),
            (Self::Target, true) => position
                .take_profit
                .filter(|level| bar.high >= *level)
                .map(|level| bar.open.max(level)),
            (Self::Target, false) => position
                .take_profit
                .filter(|level| bar.low <= *level)
                .map(|level| bar.open.min(level)),
        }
    }
}

struct Settlement {
    close_price: f64,
    price_pnl: f64,
    exit_commission: f64,
    total_commission: f64,
    swap: f64,
}

impl Settlement {
    fn cash_after(&self, cash: f64) -> f64 {
        cash + (self.price_pnl - self.exit_commission)
    }

    fn pnl(&self) -> f64 {
        self.price_pnl - self.total_commission + self.swap
    }

    fn checked_cash(&self, cash: f64) -> Result<f64, MarginError> {
        let after = self.cash_after(cash);
        if self.close_price.is_finite() && after.is_finite() && self.pnl().is_finite() {
            Ok(after)
        } else {
            Err(MarginError::ArithmeticOverflow)
        }
    }
}

#[cfg(feature = "python")]
struct PythonCommission {
    callback: Arc<Py<PyAny>>,
    error: Mutex<Option<PyErr>>,
}

#[cfg(feature = "python")]
type LiveOrder = (u64, f64, Option<f64>, Option<f64>, Option<u64>, bool);

python_fields! {
    #[pyclass]
    /// Low-level account used by the engine. Most strategies should use the ``Strategy``
    /// methods, which fill in ``price`` and ``timestamp``.
    pub struct Broker {
        /// Cash balance, excluding open profit or loss.
        pub cash: f64 => pyo3(get),
        pub initial_cash: f64,
        next_id: u64,
        next_order_id: u64,
        pub positions: Vec<Position>,
        pub trade_history: Vec<Trade>,
        pub commission: f64,
        /// Full bid–ask width in price units; supplied prices are midpoints.
        pub spread: f64,
        pub contract_size: f64,
        pub quote_to_account: f64,
        /// Overnight financing paid so far.
        pub total_swap: f64 => pyo3(get),
        pub swap_charges: Vec<SwapCharge>,
        pub(crate) risk: RiskState,
        pub(crate) order_rejections: Vec<OrderRejection>,
        pub(crate) ambiguous_brackets: Vec<i64>,
        market_orders: Option<VecDeque<MarketOrder>>,
        #[cfg(feature = "python")]
        python_commission: Option<PythonCommission>,
    }
}

// Rust-internal only, not exposed to Python
impl Broker {
    fn bid(&self, midpoint: f64) -> f64 {
        midpoint - self.spread / 2.0
    }

    fn ask(&self, midpoint: f64) -> f64 {
        midpoint + self.spread / 2.0
    }

    // Closing a position, part of a position, or a whole book all do the same four things:
    // work out the fill price, work out the PnL, charge commission, record the Trade.
    // `lots` is how much of the position to close, so a partial close is the same code
    // with a smaller number.
    fn fx_settlement(&self, position: &Position, lots: f64, price: f64) -> Settlement {
        let close_price = if position.is_long {
            self.bid(price)
        } else {
            self.ask(price)
        };
        let fee = self.commission * lots;
        self.settlement(position, lots, close_price, fee, 2.0 * fee)
    }

    fn settlement(
        &self,
        position: &Position,
        lots: f64,
        close_price: f64,
        exit_commission: f64,
        total_commission: f64,
    ) -> Settlement {
        let pnl = if position.is_long {
            (close_price - position.entry_price) * lots * self.contract_size * self.quote_to_account
        } else {
            (position.entry_price - close_price) * lots * self.contract_size * self.quote_to_account
        };

        // Financing is already in cash. Allocate it only to the trade's result.
        let swap = if lots == position.lot_size {
            position.swap
        } else {
            position.swap * (lots / position.lot_size)
        };
        Settlement {
            close_price,
            price_pnl: pnl,
            exit_commission,
            total_commission,
            swap,
        }
    }

    fn settle(&mut self, position: &Position, lots: f64, fill: Settlement, timestamp: i64) {
        self.cash = fill.cash_after(self.cash);
        self.trade_history.push(Trade {
            position_id: position.id,
            entry_order_id: position.entry_order_id,
            entry_price: position.entry_price,
            exit_price: fill.close_price,
            lot_size: lots,
            is_long: position.is_long,
            pnl: fill.pnl(),
            commission: fill.total_commission,
            entry_timestamp: position.entry_timestamp,
            exit_timestamp: timestamp,
            stop_loss: (lots == position.lot_size).then_some(position.stop_loss).flatten(),
            take_profit: (lots == position.lot_size).then_some(position.take_profit).flatten(),
            swap: fill.swap,
        });
    }

    pub(crate) fn apply_swap(
        &mut self,
        timestamp: i64,
        multiplier: f64,
        long: f64,
        short: f64,
    ) -> Result<(), SwapError> {
        let mut amounts = Vec::with_capacity(self.positions.len());
        let mut cash = self.cash;
        let mut total_swap = self.total_swap;
        for position in &self.positions {
            let rate = if position.is_long { long } else { short };
            let amount = if position.entry_timestamp < timestamp {
                rate * position.lot_size * multiplier
            } else {
                0.0
            };
            cash += amount;
            total_swap += amount;
            if !amount.is_finite()
                || !(position.swap + amount).is_finite()
                || !cash.is_finite()
                || !total_swap.is_finite()
            {
                return Err(SwapError::ArithmeticOverflow);
            }
            amounts.push(amount);
        }
        self.cash = cash;
        self.total_swap = total_swap;
        for (position, amount) in self.positions.iter_mut().zip(amounts) {
            if amount == 0.0 {
                continue;
            }
            position.swap += amount;
            self.swap_charges.push(SwapCharge {
                position_id: position.id,
                timestamp,
                lot_size: position.lot_size,
                is_long: position.is_long,
                multiplier,
                amount,
            });
        }
        Ok(())
    }

    /// Inclusive midpoint triggers: process the open first, filling crossed stops
    /// and targets there. Otherwise use the level, with stop-first range ordering.
    /// The engine calls this before the strategy, so new entries wait until the next bar.
    pub fn check_sl_tp(&mut self, bar: &Bar) -> Result<(), MarginError> {
        let exits = self.positions.iter().filter_map(|p| Self::sl_tp_fill(p, bar).map(|price| (p, price)));
        let mut fills = self.preflight_exits(exits).map_err(|error| self.fail(error))?;
        // Move the Vec out so settlement can borrow self while retain compacts
        // survivors in place. This preserves capacity and both observable orders,
        // without shifting the entire suffix after every triggered position.
        let mut positions = std::mem::take(&mut self.positions);
        positions.retain(|p| {
            if let Some(fill_price) = Self::sl_tp_fill(p, bar) {
                let fill = fills.next().unwrap_or_else(|| self.fx_settlement(p, p.lot_size, fill_price));
                self.settle(p, p.lot_size, fill, bar.timestamp);
                false
            } else {
                true
            }
        });
        self.positions = positions;
        Ok(())
    }

    fn sl_tp_fill(p: &Position, bar: &Bar) -> Option<f64> {
        // The open is observed before the unknown intrabar path. A stop gap
        // takes the adverse opening price; a target gap gets price improvement,
        // even if the range later reaches the other level. settle applies spread.
        let stop_at_open = p.stop_loss.is_some_and(|sl| {
            if p.is_long {
                bar.open <= sl
            } else {
                bar.open >= sl
            }
        });
        let target_at_open = p.take_profit.is_some_and(|tp| {
            if p.is_long {
                bar.open >= tp
            } else {
                bar.open <= tp
            }
        });
        {
            if stop_at_open || target_at_open {
                Some(bar.open)
            } else if p.is_long {
                let sl_hit = p.stop_loss.is_some_and(|sl| bar.low <= sl);
                let tp_hit = p.take_profit.is_some_and(|tp| bar.high >= tp);
                if sl_hit {
                    p.stop_loss
                } else if tp_hit {
                    p.take_profit
                } else {
                    None
                }
            } else {
                let sl_hit = p.stop_loss.is_some_and(|sl| bar.high >= sl);
                let tp_hit = p.take_profit.is_some_and(|tp| bar.low <= tp);
                if sl_hit {
                    p.stop_loss
                } else if tp_hit {
                    p.take_profit
                } else {
                    None
                }
            }
        }
    }
}

impl Broker {
    pub fn new(
        initial_cash: f64,
        commission: f64,
        spread: f64,
        contract_size: f64,
        quote_to_account: f64,
    ) -> Self {
        Broker {
            cash: initial_cash,
            initial_cash,
            next_id: 0,
            next_order_id: 0,
            positions: Vec::new(),
            trade_history: Vec::new(),
            commission,
            spread,
            contract_size,
            quote_to_account,
            total_swap: 0.0,
            swap_charges: Vec::new(),
            risk: RiskState::Disabled,
            order_rejections: Vec::new(),
            ambiguous_brackets: Vec::new(),
            market_orders: None,
            #[cfg(feature = "python")]
            python_commission: None,
        }
    }

    pub fn positions(&self) -> Vec<Position> {
        self.positions.clone()
    }

    pub fn margin(&self) -> Option<MarginConfig> {
        self.risk.config()
    }

    pub fn account_status(&self) -> &'static str {
        self.risk.status()
    }

    pub fn liquidation(&self) -> Option<Liquidation> {
        self.risk.liquidation().cloned()
    }

    pub fn with_margin(mut self, config: MarginConfig) -> Self {
        self.risk = RiskState::Active(config);
        self
    }

    /// Retain configuration and discard all previous run state.
    pub fn fresh(&self) -> Self {
        let mut broker = Self::new(
            self.initial_cash,
            self.commission,
            self.spread,
            self.contract_size,
            self.quote_to_account,
        );
        if let Some(config) = self.risk.config() {
            broker.risk = RiskState::Active(config);
        }
        #[cfg(feature = "python")]
        if let Some(commission) = &self.python_commission {
            broker.python_commission = Some(PythonCommission {
                callback: Arc::clone(&commission.callback),
                error: Mutex::new(None),
            });
        }
        broker
    }

    pub fn buy(
        &mut self,
        price: f64,
        lot_size: f64,
        timestamp: i64,
        stop_loss: Option<f64>,
        take_profit: Option<f64>,
    ) -> OrderResult {
        self.open(Entry {
            order_id: None,
            is_long: true,
            price,
            lot_size,
            timestamp,
            stop_loss,
            take_profit,
        })
    }

    pub fn sell(
        &mut self,
        price: f64,
        lot_size: f64,
        timestamp: i64,
        stop_loss: Option<f64>,
        take_profit: Option<f64>,
    ) -> OrderResult {
        self.open(Entry {
            order_id: None,
            is_long: false,
            price,
            lot_size,
            timestamp,
            stop_loss,
            take_profit,
        })
    }

    fn open(&mut self, entry: Entry) -> OrderResult {
        if self.market_orders.is_some() {
            self.queue_entry(MarketOrder::Entry(entry));
            return OrderResult {
                outcome: OrderOutcome::Queued,
            };
        }
        self.fill_entry(entry, None)
    }

    fn queue_entry(&mut self, entry: MarketOrder) {
        let Some(orders) = &mut self.market_orders else {
            return;
        };
        let exclusive = self.risk.reference_policy().is_some_and(|policy| policy.exclusive_orders);
        if exclusive {
            orders.retain(|order| matches!(order, MarketOrder::Exit { kind: ExitOrder::Bracket(_), .. }));
            for position in &self.positions {
                orders.push_front(MarketOrder::exit(
                    &mut self.next_order_id, position.id, ExitOrder::Close(CloseSize::Full),
                ));
            }
        }
        orders.push_back(entry);
    }

    /// Submit a reference market, stop, limit, or stop-limit order. Its ID is local to this run.
    pub fn submit_reference_order(&mut self, order: ReferenceOrder, price: f64) -> Option<u64> {
        let (_, policy) = self.risk.reference_margin()?;
        self.market_orders.as_ref()?;
        if !order.size.is_finite()
            || order.size == 0.0
            || (order.size.abs() >= 1.0 && order.size.fract() != 0.0)
            || [order.limit, order.stop, order.stop_loss, order.take_profit]
                .into_iter()
                .flatten()
                .any(|level| !level.is_finite() || level <= 0.0)
        {
            return None;
        }
        let buy = order.size > 0.0;
        let entry = order
            .limit
            .or(order.stop)
            .unwrap_or_else(|| policy.entry_price(price, buy));
        let (lower, upper) = if buy {
            (order.stop_loss, order.take_profit)
        } else {
            (order.take_profit, order.stop_loss)
        };
        if !(lower.unwrap_or(f64::NEG_INFINITY) < entry && entry < upper.unwrap_or(f64::INFINITY)) {
            return None;
        }
        let id = self.next_order_id;
        self.next_order_id += 1;
        self.queue_entry(MarketOrder::Pending { id, order });
        Some(id)
    }

    pub fn cancel_reference_order(&mut self, id: u64) -> bool {
        let Some(orders) = &mut self.market_orders else {
            return false;
        };
        let Some(index) = orders.iter().position(|order| order.id() == Some(id)) else {
            return false;
        };
        if let Some(MarketOrder::Exit { position_id, kind: ExitOrder::Bracket(bracket), .. }) =
            orders.remove(index)
            && let Some(position) = self.positions.iter_mut().find(|p| p.id == position_id)
        {
            match bracket {
                Bracket::Stop => position.stop_loss = None,
                Bracket::Target => position.take_profit = None,
            }
        }
        true
    }

    pub fn reference_orders(&self) -> impl Iterator<Item = (u64, ReferenceOrder)> + '_ {
        self.market_orders
            .iter()
            .flatten()
            .filter_map(|order| match order {
                MarketOrder::Pending { id, order } => Some((*id, *order)),
                _ => None,
            })
    }

    fn fill_entry(&mut self, entry: Entry, prepared: Option<(f64, f64)>) -> OrderResult {
        if let Some(result) = self.admit(&entry) {
            return result;
        }
        let Entry {
            order_id,
            is_long,
            price,
            lot_size,
            timestamp,
            stop_loss,
            take_profit,
        } = entry;
        let (fill_price, fee) = prepared.unwrap_or_else(|| {
            if let Some(policy) = self.risk.reference_policy() {
                let fill = policy.entry_price(price, is_long);
                (fill, policy.commission(lot_size, fill))
            } else {
                let fill = if is_long { self.ask(price) } else { self.bid(price) };
                (fill, self.commission * lot_size)
            }
        });
        self.cash -= fee;
        let id = self.next_id;
        self.next_id += 1;
        self.positions.push(Position {
            id,
            entry_order_id: order_id,
            entry_price: fill_price,
            lot_size,
            is_long,
            entry_timestamp: timestamp,
            stop_loss,
            take_profit,
            swap: 0.0,
        });
        OrderResult {
            outcome: OrderOutcome::Filled(id),
        }
    }

    pub fn close_position(
        &mut self,
        id: u64,
        price: f64,
        timestamp: i64,
    ) -> Result<(), MarginError> {
        if self.queue_close(id, CloseSize::Full) {
            return Ok(());
        }
        if let Some(index) = self.positions.iter().position(|p| p.id == id) {
            let p = &self.positions[index];
            let fill = self.checked_settlement(p, p.lot_size, price, self.cash)
                .map_err(|error| self.fail(error))?;
            let position = self.positions.remove(index);
            self.settle(&position, position.lot_size, fill, timestamp);
        }
        Ok(())
    }

    /// Close part of a position, leaving the rest open. Scaling out of a winner.
    ///
    /// Asking for at least the full size just closes it outright, so callers don't
    /// have to check the remaining size before every call.
    pub fn close_partial(
        &mut self,
        id: u64,
        lot_size: f64,
        price: f64,
        timestamp: i64,
    ) -> Result<(), MarginError> {
        if lot_size <= 0.0 {
            return Ok(()); // closing zero (or negative) lots would book PnL out of thin air
        }
        if self.queue_close(id, CloseSize::Partial(lot_size)) {
            return Ok(());
        }
        let Some(index) = self.positions.iter().position(|p| p.id == id) else {
            return Ok(());
        };

        if lot_size >= self.positions[index].lot_size {
            return self.close_position(id, price, timestamp);
        }

        let fill = self.checked_settlement(&self.positions[index], lot_size, price, self.cash)
            .map_err(|error| self.fail(error))?;

        // Keep the original lots and financing for settlement before reducing
        // the survivor. Settlement also needs a separate borrow of self.
        let position = self.positions[index].clone();
        self.positions[index].lot_size -= lot_size;
        self.positions[index].swap -= position.swap * (lot_size / position.lot_size);
        self.settle(&position, lot_size, fill, timestamp);
        Ok(())
    }

    /// Move a position's stop loss. This is how a trailing stop works: the strategy
    /// calls it each bar as price advances, instead of closing and reopening (which
    /// would pay spread and commission all over again).
    ///
    /// No check that the stop only moves in the profitable direction — widening a stop
    /// is a legitimate thing to do, so that call belongs to the strategy. Returns false
    /// if no position has that id.
    pub fn update_sl(&mut self, id: u64, stop_loss: f64) -> bool {
        self.set_bracket(id, Bracket::Stop, Some(stop_loss))
    }

    fn set_bracket(&mut self, id: u64, kind: Bracket, level: Option<f64>) -> bool {
        match self.positions.iter_mut().find(|p| p.id == id) {
            Some(position) => {
                match kind {
                    Bracket::Stop => position.stop_loss = level,
                    Bracket::Target => position.take_profit = level,
                }
                if let Some(orders) = &mut self.market_orders {
                    orders.retain(|order| {
                        !matches!(order,
                        MarketOrder::Exit { position_id: other, kind: ExitOrder::Bracket(existing), .. }
                        if *other == id && *existing == kind)
                    });
                    if level.is_some() {
                        ExitOrder::queue_bracket(orders, &mut self.next_order_id, id, kind);
                    }
                }
                true
            }
            None => false,
        }
    }

    pub fn close_all(&mut self, price: f64, timestamp: i64) -> Result<(), MarginError> {
        if let Some(orders) = &mut self.market_orders {
            for position in &self.positions {
                orders.push_front(MarketOrder::exit(
                    &mut self.next_order_id, position.id, ExitOrder::Close(CloseSize::Full),
                ));
            }
            return Ok(());
        }
        let mut fills = self.preflight_exits(self.positions.iter().map(|p| (p, price)))
            .map_err(|error| self.fail(error))?;
        // take() hands us the Vec by value, so settle is free to borrow self mutably.
        // drain() would still be holding a borrow on self.positions here.
        for position in std::mem::take(&mut self.positions) {
            let fill = fills.next().unwrap_or_else(|| self.fx_settlement(&position, position.lot_size, price));
            self.settle(&position, position.lot_size, fill, timestamp);
        }
        Ok(())
    }

    pub fn equity(&self, current_price: f64) -> f64 {
        self.cash + self.unrealized_pnl(current_price)
    }

    fn unrealized_pnl(&self, current_price: f64) -> f64 {
        self.positions
            .iter()
            .map(|p| {
                if p.is_long {
                    (self.bid(current_price) - p.entry_price)
                        * p.lot_size
                        * self.contract_size
                        * self.quote_to_account
                } else {
                    (p.entry_price - self.ask(current_price))
                        * p.lot_size
                        * self.contract_size
                        * self.quote_to_account
                }
            })
            .sum()
    }
}

impl Broker {
    pub fn is_active(&self) -> bool {
        matches!(self.risk, RiskState::Disabled | RiskState::Active(_))
    }

    fn valuation(&self, price: f64) -> Result<(f64, f64), MarginError> {
        let equity = self.equity(price);
        let lots: f64 = self.positions.iter().map(|p| p.lot_size).sum();
        let used = self.risk.config().map_or(0.0, |config| {
            config.required(lots, price, self.contract_size, self.quote_to_account)
        });
        if !equity.is_finite() || !used.is_finite() {
            return Err(MarginError::ArithmeticOverflow);
        }
        Ok((equity, used))
    }

    pub fn used_margin(&self, price: f64) -> Result<f64, MarginError> {
        Ok(self.valuation(price)?.1)
    }

    pub fn free_margin(&self, price: f64) -> Result<f64, MarginError> {
        let (equity, used) = self.valuation(price)?;
        Ok(equity - used)
    }

    fn reject(&mut self, rejection: OrderRejection) -> OrderResult {
        self.order_rejections.push(rejection.clone());
        OrderResult {
            outcome: OrderOutcome::Rejected(rejection),
        }
    }

    fn admit(&mut self, entry: &Entry) -> Option<OrderResult> {
        if self.risk.config()?.is_reference() && self.is_active() {
            // The queued reference fill checks buying power against the bar's close.
            return None;
        }
        let mut rejection = OrderRejection {
            timestamp: entry.timestamp,
            is_long: entry.is_long,
            lot_size: entry.lot_size,
            price: entry.price,
            reason: RejectionReason::ArithmeticOverflow,
            equity_after_entry: None,
            required_margin: None,
        };
        if self.enforce_margin(entry.price, entry.timestamp).is_err() {
            return Some(self.reject(rejection));
        }
        if !self.is_active() {
            rejection.reason = RejectionReason::AccountLiquidated;
            return Some(self.reject(rejection));
        }
        let config = self.risk.config()?;
        let (equity, _) = match self.valuation(entry.price) {
            Ok(mark) => mark,
            Err(_) => return Some(self.reject(rejection)),
        };
        let bid = self.bid(entry.price);
        let ask = self.ask(entry.price);
        let after = equity - self.commission * entry.lot_size
            + (bid - ask) * entry.lot_size * self.contract_size * self.quote_to_account;
        let resulting_lots =
            self.positions.iter().map(|p| p.lot_size).sum::<f64>() + entry.lot_size;
        let required = config.required(
            resulting_lots,
            entry.price,
            self.contract_size,
            self.quote_to_account,
        );
        rejection.equity_after_entry = after.is_finite().then_some(after);
        rejection.required_margin = required.is_finite().then_some(required);
        if !bid.is_finite()
            || !ask.is_finite()
            || !resulting_lots.is_finite()
            || !after.is_finite()
            || !required.is_finite()
        {
            return Some(self.reject(rejection));
        }
        if after <= 0.0 || after < required {
            rejection.reason = RejectionReason::InsufficientMargin;
            return Some(self.reject(rejection));
        }
        None
    }

    fn fail(&mut self, error: MarginError) -> MarginError {
        if let Some(config) = self.risk.config() {
            self.risk = RiskState::Failed { config, error };
        }
        error
    }

    fn reference_commission(
        &self,
        policy: ReferenceBroker,
        size: f64,
        price: f64,
    ) -> Result<f64, MarginError> {
        #[cfg(feature = "python")]
        if let Some(commission) = &self.python_commission {
            let result = Python::attach(|py| {
                let fee: f64 = commission.callback.call1(py, (size, price))?.extract(py)?;
                if fee.is_finite() {
                    Ok(fee)
                } else {
                    Err(PyValueError::new_err("commission callback must return a finite fee"))
                }
            });
            return result.map_err(|error| {
                // Preserve the original Python exception across the Rust execution path.
                *commission.error.lock().unwrap() = Some(error);
                MarginError::CommissionCallback
            });
        }
        Ok(policy.commission(size.abs(), price))
    }

    #[cfg(feature = "python")]
    pub(crate) fn set_python_commission(&mut self, callback: Option<Py<PyAny>>) {
        self.python_commission = callback.map(|callback| PythonCommission {
            callback: Arc::new(callback),
            error: Mutex::new(None),
        });
    }

    #[cfg(feature = "python")]
    pub(crate) fn python_error(&mut self, error: MarginError) -> PyErr {
        if error == MarginError::CommissionCallback
            && let Some(commission) = &mut self.python_commission
            && let Some(original) = commission.error.get_mut().unwrap().take()
        {
            return original;
        }
        error.into()
    }

    fn checked_settlement(
        &self,
        p: &Position,
        lots: f64,
        price: f64,
        cash: f64,
    ) -> Result<Settlement, MarginError> {
        if let RiskState::Failed { error, .. } = self.risk {
            return Err(error);
        }
        let fill = if let Some(policy) = self.risk.reference_policy() {
            // Both reports use the closed trade's signed size, even for a partial exit.
            let size = if p.is_long { lots } else { -lots };
            let exit_fee = self.reference_commission(policy, size, price)?;
            let entry_fee = self.reference_commission(policy, size, p.entry_price)?;
            self.settlement(p, lots, price, exit_fee, exit_fee + entry_fee)
        } else {
            self.fx_settlement(p, lots, price)
        };
        if self.risk.config().is_some() {
            fill.checked_cash(cash)?;
        }
        Ok(fill)
    }

    /// Retain the checked fills so a batch never calls user code again during settlement.
    fn preflight_exits<'a>(
        &self,
        exits: impl Iterator<Item = (&'a Position, f64)>,
    ) -> Result<std::vec::IntoIter<Settlement>, MarginError> {
        if let RiskState::Failed { error, .. } = self.risk {
            return Err(error);
        }
        let mut fills = Vec::new();
        if self.risk.config().is_none() {
            return Ok(fills.into_iter());
        }
        let mut cash = self.cash;
        for (position, price) in exits {
            let fill = self.checked_settlement(position, position.lot_size, price, cash)?;
            cash = fill.cash_after(cash);
            fills.push(fill);
        }
        Ok(fills.into_iter())
    }

    #[inline]
    fn enforce_margin(&mut self, price: f64, timestamp: i64) -> Result<(), MarginError> {
        match &self.risk {
            RiskState::Disabled | RiskState::Liquidated { .. } => Ok(()),
            RiskState::Active(config) => {
                self.enforce_active_margin(config.clone(), price, timestamp)
            }
            RiskState::Failed { error, .. } => Err(*error),
        }
    }

    fn enforce_active_margin(
        &mut self,
        config: MarginConfig,
        price: f64,
        timestamp: i64,
    ) -> Result<(), MarginError> {
        let (equity, used) = self.valuation(price)?;
        let reason = if equity <= 0.0 {
            LiquidationReason::NonpositiveEquity
        } else if !self.positions.is_empty() && equity <= config.maintenance(used) {
            LiquidationReason::MaintenanceMargin
        } else {
            return Ok(());
        };
        let count = self.positions.len();
        let orders = self.market_orders.take();
        let result = self.close_all(price, timestamp);
        self.market_orders = orders;
        result?;
        if config.is_reference() {
            self.cash = 0.0;
        }
        self.risk = RiskState::Liquidated {
            config,
            event: Liquidation {
                timestamp,
                price,
                reason,
                equity_before: equity,
                used_margin: used,
                positions_closed: count,
                cash_after: self.cash,
            },
        };
        Ok(())
    }

    pub(crate) fn queue_market_orders(&mut self) {
        self.market_orders = Some(VecDeque::new());
    }

    pub(crate) fn finish_market_orders(&mut self) {
        // Reference strategies can inspect still-live orders in the run result.
        if self.risk.reference_margin().is_none()
            && let Some(orders) = &mut self.market_orders
        {
            orders.clear();
        }
    }

    fn queue_close(&mut self, id: u64, size: CloseSize) -> bool {
        let Some(orders) = &mut self.market_orders else {
            return false;
        };
        if self.positions.iter().any(|position| position.id == id) {
            orders.push_front(MarketOrder::exit(&mut self.next_order_id, id, ExitOrder::Close(size)));
        }
        true
    }

    pub(crate) fn queue_finalization(&mut self) {
        if let Some(orders) = &mut self.market_orders {
            for position in self.positions.iter().rev() {
                orders.push_front(MarketOrder::exit(
                    &mut self.next_order_id, position.id, ExitOrder::Close(CloseSize::Full),
                ));
            }
        }
    }

    pub(crate) fn process_market_orders(
        &mut self,
        bar: &Bar,
        (price, timestamp): (f64, i64),
    ) -> Result<(), MarginError> {
        // Temporarily take the queue so broker operations settle fills immediately.
        let mut orders = self.market_orders.take().unwrap_or_default();
        let closed = self.trade_history.len();
        let result = self.fill_market_orders(&mut orders, bar, price, timestamp);
        if self.trade_history.len() != closed {
            orders.retain(|order| match order {
                MarketOrder::Exit { position_id, .. } => self.positions.iter().any(|p| p.id == *position_id),
                _ => true,
            });
        }
        self.market_orders = Some(orders);
        result
    }

    fn fill_market_orders(
        &mut self,
        orders: &mut VecDeque<MarketOrder>,
        bar: &Bar,
        price: f64,
        timestamp: i64,
    ) -> Result<(), MarginError> {
        if self.risk.reference_margin().is_none() {
            self.enforce_margin(bar.open, bar.timestamp)?;
        }
        if !self.is_active() {
            orders.clear();
            return Ok(());
        }
        loop {
            let mut new_brackets = false;
            let mut new_targets = VecDeque::new();
            // Orders created by a fill join the next pass over this same candle.
            for order in std::mem::take(orders) {
                match order {
                    MarketOrder::Entry(mut entry) => {
                        entry.price = price;
                        entry.timestamp = timestamp;
                        new_brackets |= self.fill_queued_entry(entry, bar.close, orders, &mut new_targets)?;
                    }
                    MarketOrder::Pending { id, mut order } => {
                        let trigger = order.stop;
                        let Some((price, timestamp)) = order.fill(bar, (price, timestamp)) else {
                            orders.push_back(MarketOrder::Pending { id, order });
                            continue;
                        };
                        let entry = Entry {
                            order_id: Some(id),
                            is_long: order.size > 0.0,
                            price,
                            lot_size: order.size.abs(),
                            timestamp,
                            stop_loss: order.stop_loss,
                            take_profit: order.take_profit,
                        };
                        let has_brackets = self.fill_queued_entry(entry, bar.close, orders, &mut new_targets)?;
                        let market = trigger.is_none() && order.limit.is_none();
                        let clear_target = trigger.is_some()
                            && order.limit.is_none()
                            && order.take_profit.is_some_and(|target| {
                                if order.size > 0.0 {
                                    target <= bar.high
                                        && order.stop_loss.is_none_or(|stop| stop < bar.low)
                                } else {
                                    target >= bar.low
                                        && order.stop_loss.is_none_or(|stop| stop > bar.high)
                                }
                            });
                        if has_brackets {
                            if market || clear_target {
                                new_brackets = true;
                            } else if [order.stop_loss, order.take_profit]
                                .into_iter()
                                .flatten()
                                .any(|level| bar.low <= level && level <= bar.high)
                            {
                                self.ambiguous_brackets.push(bar.timestamp);
                            }
                        }
                    }
                    MarketOrder::Exit {
                        position_id,
                        kind: ExitOrder::Close(CloseSize::Full),
                        ..
                    } => {
                        self.close_position(position_id, price, timestamp)?;
                    }
                    MarketOrder::Exit {
                        position_id,
                        kind: ExitOrder::Close(CloseSize::Partial(lots)),
                        ..
                    } => {
                        self.close_partial(position_id, lots, price, timestamp)?;
                    }
                    MarketOrder::Exit { id, position_id, kind: ExitOrder::Bracket(kind) } => {
                        if let Some(position) =
                            self.positions.iter().find(|position| position.id == position_id)
                        {
                            if let Some(exit) = kind.fill(position, bar) {
                                self.close_position(position_id, exit, bar.timestamp)?;
                            } else {
                                orders.push_back(MarketOrder::Exit { id, position_id, kind: ExitOrder::Bracket(kind) });
                            }
                        }
                    }
                }
            }
            // A new target joins behind all surviving orders from this pass.
            orders.append(&mut new_targets);
            if !new_brackets {
                break;
            }
        }
        self.enforce_margin(bar.close, bar.timestamp)
    }

    fn fill_queued_entry(
        &mut self,
        mut entry: Entry,
        close: f64,
        orders: &mut VecDeque<MarketOrder>,
        targets: &mut VecDeque<MarketOrder>,
    ) -> Result<bool, MarginError> {
        let prepared = if let Some((config, policy)) = self.risk.reference_margin() {
            let Some(fill) = self.prepare_reference_entry(&mut entry, close, config.clone(), policy)? else {
                return Ok(false);
            };
            Some(fill)
        } else {
            None
        };
        let (has_stop, has_target) = (entry.stop_loss.is_some(), entry.take_profit.is_some());
        if let OrderOutcome::Filled(id) = self.fill_entry(entry, prepared).outcome {
            if has_stop {
                ExitOrder::queue_bracket(orders, &mut self.next_order_id, id, Bracket::Stop);
            }
            if has_target {
                ExitOrder::queue_bracket(targets, &mut self.next_order_id, id, Bracket::Target);
            }
            return Ok(has_stop || has_target);
        }
        Ok(false)
    }

    fn prepare_reference_entry(
        &mut self,
        entry: &mut Entry,
        close: f64,
        config: MarginConfig,
        policy: ReferenceBroker,
    ) -> Result<Option<(f64, f64)>, MarginError> {
        let side = if entry.is_long { 1.0 } else { -1.0 };
        let requested = entry.lot_size;
        let entry_price = policy.entry_price(entry.price, entry.is_long);
        let order_fee = self.reference_commission(policy, side * entry.lot_size, entry.price)?;
        let unit_cost = entry_price + order_fee / entry.lot_size;
        let (mut equity, used) = self.valuation(close)?;
        let mut buying_power = config.buying_power(equity, used);
        if !unit_cost.is_finite() || !buying_power.is_finite() {
            return Err(MarginError::ArithmeticOverflow);
        }
        if entry.lot_size < 1.0 && unit_cost > 0.0 {
            let budget = buying_power * entry.lot_size;
            // Python's positive float floor division uses the remainder to avoid
            // rounding a ratio just below a whole unit up to that unit.
            entry.lot_size = ((budget - budget % unit_cost) / unit_cost).round();
        }
        if entry.lot_size >= 1.0
            && entry.price > 0.0
            && !policy.hedging
            && self.net_reference_entry(entry)?
        {
            if entry.lot_size == 0.0 {
                return Ok(None);
            }
            let (net_equity, net_margin) = self.valuation(close)?;
            equity = net_equity;
            buying_power = config.buying_power(equity, net_margin);
        }
        if !buying_power.is_finite() {
            return Err(MarginError::ArithmeticOverflow);
        }
        let cost = entry.lot_size * unit_cost;
        if entry.lot_size >= 1.0 && entry.price > 0.0 && cost <= buying_power {
            let fee = self.reference_commission(policy, side * entry.lot_size, entry_price)?;
            if !(self.cash - fee).is_finite() {
                return Err(MarginError::ArithmeticOverflow);
            }
            return Ok(Some((entry_price, fee)));
        }
        self.reject(OrderRejection {
            timestamp: entry.timestamp,
            is_long: entry.is_long,
            lot_size: requested,
            price: entry.price,
            reason: RejectionReason::InsufficientMargin,
            equity_after_entry: Some(equity),
            required_margin: None,
        });
        Ok(None)
    }

    fn net_reference_entry(&mut self, entry: &mut Entry) -> Result<bool, MarginError> {
        // ponytail: reuse checked partial settlement per trade; a sweep over a very large
        // book can pay for repeated Vec removals. Batch preflight/compaction if that dominates.
        let mut netted = false;
        while entry.lot_size > 0.0 {
            let Some(position) = self
                .positions
                .iter()
                .find(|position| position.is_long != entry.is_long)
            else {
                break;
            };
            let closing = position.lot_size.min(entry.lot_size);
            self.close_partial(position.id, closing, entry.price, entry.timestamp)?;
            entry.lot_size -= closing;
            netted = true;
        }
        Ok(netted)
    }

    #[inline]
    pub(crate) fn begin_bar(&mut self, bar: &Bar) -> Result<(), MarginError> {
        self.enforce_margin(bar.open, bar.timestamp)?;
        self.check_sl_tp(bar)?;
        self.enforce_margin(bar.close, bar.timestamp)
    }

    #[inline]
    pub(crate) fn end_bar(&mut self, bar: &Bar) -> Result<f64, MarginError> {
        self.enforce_margin(bar.close, bar.timestamp)?;
        Ok(self.equity(bar.close))
    }

    pub(crate) fn finalize(&mut self, bar: &Bar) -> Result<(), MarginError> {
        self.close_all(bar.close, bar.timestamp)?;
        self.enforce_margin(bar.close, bar.timestamp)
    }
}

// Python inputs are checked before the native methods can mutate account state.
#[cfg(feature = "python")]
#[pymethods]
impl Broker {
    #[new]
    #[pyo3(signature = (initial_cash, commission, spread, contract_size, quote_to_account, *, margin=None))]
    fn py_new(
        initial_cash: f64,
        commission: f64,
        spread: f64,
        contract_size: f64,
        quote_to_account: f64,
        margin: Option<MarginConfig>,
    ) -> PyResult<Self> {
        validation::config(
            initial_cash,
            commission,
            spread,
            contract_size,
            quote_to_account,
        )?;
        let mut broker = Self::new(
            initial_cash,
            commission,
            spread,
            contract_size,
            quote_to_account,
        );
        if let Some(config) = margin {
            broker = broker.with_margin(config);
        }
        Ok(broker)
    }

    /// Snapshots of the open positions.
    #[pyo3(name = "positions")]
    fn py_positions(&self) -> Vec<Position> {
        self.positions()
    }

    /// Number of open positions.
    #[getter]
    fn position_count(&self) -> usize {
        self.positions.len()
    }

    /// Whether any position is open.
    #[getter]
    fn has_positions(&self) -> bool {
        !self.positions.is_empty()
    }

    #[getter]
    fn _position_size(&self) -> f64 {
        self.positions.iter().map(|p| if p.is_long { p.lot_size } else { -p.lot_size }).sum()
    }

    fn _position_pl(&self, price: f64) -> f64 {
        self.unrealized_pnl(price)
    }

    #[getter]
    fn _position_invested(&self) -> f64 {
        self.positions.iter().map(|p| p.lot_size * p.entry_price).sum()
    }

    fn _submit_reference_order(
        &mut self,
        price: f64,
        size: f64,
        limit: Option<f64>,
        stop: Option<f64>,
        stop_loss: Option<f64>,
        take_profit: Option<f64>,
    ) -> PyResult<u64> {
        let order = ReferenceOrder { size, limit, stop, stop_loss, take_profit };
        self.submit_reference_order(order, price).ok_or_else(|| {
            pyo3::exceptions::PyValueError::new_err(
                "invalid order size or price levels: SL and TP must bracket the entry in trade direction",
            )
        })
    }

    fn _cancel_reference_order(&mut self, id: u64) -> bool {
        self.cancel_reference_order(id)
    }

    fn _reference_order_stop(&self, id: u64) -> Option<f64> {
        self.reference_orders().find(|(order_id, _)| *order_id == id)?.1.stop
    }

    fn _reference_order_is_live(&self, id: u64) -> bool {
        self.market_orders.iter().flatten().any(|order| order.id() == Some(id))
    }

    fn _reference_orders(&self) -> Vec<LiveOrder> {
        self.market_orders.iter().flatten().filter_map(|order| match order {
            MarketOrder::Pending { id, order } => {
                Some((*id, order.size, order.limit, order.stop, None, false))
            }
            MarketOrder::Exit { id, position_id, kind } => {
                let position = self.positions.iter().find(|p| p.id == *position_id)?;
                let (lots, limit, stop, contingent) = match kind {
                    ExitOrder::Close(CloseSize::Full) => (position.lot_size, None, None, false),
                    ExitOrder::Close(CloseSize::Partial(lots)) => (*lots, None, None, false),
                    ExitOrder::Bracket(Bracket::Stop) => (position.lot_size, None, position.stop_loss, true),
                    ExitOrder::Bracket(Bracket::Target) => (position.lot_size, position.take_profit, None, true),
                };
                let size = if position.is_long { -lots } else { lots };
                Some((*id, size, limit, stop, Some(*position_id), contingent))
            }
            MarketOrder::Entry(_) => None,
        }).collect()
    }

    fn _set_reference_exit(&mut self, id: u64, stop: bool, level: Option<f64>) -> PyResult<()> {
        if let Some(level) = level {
            validation::positive(if stop { "sl" } else { "tp" }, level)?;
        }
        let kind = if stop { Bracket::Stop } else { Bracket::Target };
        self.set_bracket(id, kind, level);
        Ok(())
    }

    fn _position_by_id(&self, id: u64) -> Option<Position> {
        self.positions.iter().find(|position| position.id == id).cloned()
    }

    fn _closed_trade_by_id(&self, id: u64) -> Option<Trade> {
        self.trade_history.iter().rev().find(|trade| trade.position_id == id).cloned()
    }

    fn _closed_trades(&self) -> Vec<Trade> {
        self.trade_history.clone()
    }

    /// The margin settings, or None.
    #[getter(margin)]
    fn py_margin(&self) -> Option<MarginConfig> {
        self.margin()
    }

    /// "unrestricted", "active", "liquidated" or "failed".
    #[getter(account_status)]
    fn py_account_status(&self) -> &'static str {
        self.account_status()
    }

    /// Details of the stop-out, or None.
    #[getter(liquidation)]
    fn py_liquidation(&self) -> Option<Liquidation> {
        self.liquidation()
    }

    /// Orders refused so far.
    #[getter]
    fn order_rejections(&self) -> Vec<OrderRejection> {
        self.order_rejections.clone()
    }

    /// Margin held by open positions at ``price``.
    #[pyo3(name = "used_margin")]
    fn py_used_margin(&self, price: f64) -> PyResult<f64> {
        validation::positive("price", price)?;
        Ok(self.used_margin(price)?)
    }

    /// Equity minus used margin at ``price``.
    #[pyo3(name = "free_margin")]
    fn py_free_margin(&self, price: f64) -> PyResult<f64> {
        validation::positive("price", price)?;
        Ok(self.free_margin(price)?)
    }

    /// Open a long position at midpoint ``price`` plus half the spread.
    #[pyo3(name = "buy")]
    fn py_buy(
        &mut self,
        price: f64,
        lot_size: f64,
        timestamp: i64,
        stop_loss: Option<f64>,
        take_profit: Option<f64>,
    ) -> PyResult<OrderResult> {
        validation::order(price, lot_size, stop_loss, take_profit)?;
        Ok(self.buy(price, lot_size, timestamp, stop_loss, take_profit))
    }

    /// Open a short position at midpoint ``price`` minus half the spread.
    #[pyo3(name = "sell")]
    fn py_sell(
        &mut self,
        price: f64,
        lot_size: f64,
        timestamp: i64,
        stop_loss: Option<f64>,
        take_profit: Option<f64>,
    ) -> PyResult<OrderResult> {
        validation::order(price, lot_size, stop_loss, take_profit)?;
        Ok(self.sell(price, lot_size, timestamp, stop_loss, take_profit))
    }

    /// Close one position. Does nothing if it is not open.
    #[pyo3(name = "close_position")]
    fn py_close_position(&mut self, id: u64, price: f64, timestamp: i64) -> PyResult<()> {
        validation::positive("price", price)?;
        self.close_position(id, price, timestamp)?;
        Ok(())
    }

    /// Close part of a position.
    #[pyo3(name = "close_partial")]
    fn py_close_partial(
        &mut self,
        id: u64,
        lot_size: f64,
        price: f64,
        timestamp: i64,
    ) -> PyResult<()> {
        validation::finite("lot_size", lot_size)?;
        validation::positive("price", price)?;
        self.close_partial(id, lot_size, price, timestamp)?;
        Ok(())
    }

    /// Move a stop loss. Returns False if the position is not open.
    #[pyo3(name = "update_sl")]
    fn py_update_sl(&mut self, id: u64, stop_loss: f64) -> PyResult<bool> {
        validation::positive("stop_loss", stop_loss)?;
        Ok(self.update_sl(id, stop_loss))
    }

    /// Close every position.
    #[pyo3(name = "close_all")]
    fn py_close_all(&mut self, price: f64, timestamp: i64) -> PyResult<()> {
        validation::positive("price", price)?;
        self.close_all(price, timestamp)?;
        Ok(())
    }

    /// Cash plus open profit or loss at ``current_price``.
    #[pyo3(name = "equity")]
    fn py_equity(&self, current_price: f64) -> PyResult<f64> {
        validation::positive("price", current_price)?;
        Ok(self.equity(current_price))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn stop_batch_overflow_preserves_every_position_and_cash() {
        let mut broker = Broker::new(1e308, 0.0, 0.0, 1e308, 1.0)
            .with_margin(MarginConfig::new(1e308, 0.5).unwrap());
        broker.buy(1.0, 0.1, 0, None, Some(1.1));
        broker.buy(1.0, 0.1, 0, None, Some(1e308));
        let bar = Bar::new(1, 1.0, f64::MAX, 1.0, 1.0, 0.0);
        assert_eq!(
            broker.check_sl_tp(&bar),
            Err(MarginError::ArithmeticOverflow)
        );
        assert_eq!(broker.cash, 1e308);
        assert_eq!(broker.positions.len(), 2);
        assert!(broker.trade_history.is_empty());
        assert_eq!(broker.account_status(), "failed");
    }

    fn test_broker(commission: f64, spread: f64) -> Broker {
        Broker::new(10_000.0, commission, spread, 100_000.0, 1.0)
    }

    // f64 arithmetic isn't exact, so compare with a tolerance instead of assert_eq!
    fn assert_close(a: f64, b: f64) {
        assert!((a - b).abs() < 1e-6, "expected {b}, got {a}");
    }

    // 0 = survivor, 1 = stop only, 2 = target only, 3 = both touched.
    // Unique timestamps and sizes identify settlement order independently of IDs.
    fn check_batch_exits(kinds: &[u8]) {
        for long_first in [true, false] {
            let mut broker = Broker::new(10_000.0, 7.0, 0.0001, 100_000.0, 1.27);
            let mut survivors = Vec::new();
            let mut expected_trades = Vec::new();
            let mut expected_cash = 10_000.0;
            for (i, &kind) in kinds.iter().enumerate() {
                let is_long = if i % 2 == 0 { long_first } else { !long_first };
                let lots = (i + 1) as f64 * 0.01;
                let stop = if is_long { 1.09 } else { 1.11 };
                let target = if is_long { 1.11 } else { 1.09 };
                let sl = if kind == 1 || kind == 3 {
                    Some(stop)
                } else if kind == 0 && i % 2 == 0 {
                    Some(if is_long { 1.08 } else { 1.12 })
                } else {
                    None
                };
                let tp = if kind == 2 || kind == 3 {
                    Some(target)
                } else if kind == 0 && i % 2 == 0 {
                    Some(if is_long { 1.12 } else { 1.08 })
                } else {
                    None
                };
                if is_long {
                    broker.buy(1.1, lots, i as i64, sl, tp);
                } else {
                    broker.sell(1.1, lots, i as i64, sl, tp);
                }
                expected_cash -= 7.0 * lots;
                if kind == 0 {
                    survivors.push(broker.positions.last().unwrap().clone());
                } else {
                    let fill = if kind == 2 { target } else { stop };
                    let exit = fill + if is_long { -0.00005 } else { 0.00005 };
                    let gross_pnl =
                        (if kind == 2 { 0.0099 } else { -0.0101 }) * lots * 100_000.0 * 1.27;
                    expected_cash += gross_pnl - 7.0 * lots;
                    expected_trades.push((i as i64, is_long, lots, exit, gross_pnl - 14.0 * lots));
                }
            }
            let capacity = broker.positions.capacity();
            let bar = Bar::new(100, 1.1, 1.11, 1.09, 1.1, 0.0);
            broker.check_sl_tp(&bar).unwrap();
            assert_eq!(broker.positions.capacity(), capacity);
            assert_eq!(broker.positions.len(), survivors.len());
            for (actual, expected) in broker.positions.iter().zip(&survivors) {
                assert_eq!(actual.id, expected.id);
                assert_eq!(actual.entry_timestamp, expected.entry_timestamp);
                assert_eq!(actual.is_long, expected.is_long);
                assert_eq!(actual.entry_price, expected.entry_price);
                assert_eq!(actual.lot_size, expected.lot_size);
                assert_eq!(actual.stop_loss, expected.stop_loss);
                assert_eq!(actual.take_profit, expected.take_profit);
            }
            assert_eq!(broker.trade_history.len(), expected_trades.len());
            for (trade, &(timestamp, is_long, lots, exit, pnl)) in
                broker.trade_history.iter().zip(&expected_trades)
            {
                assert_eq!(trade.entry_timestamp, timestamp);
                assert_eq!(trade.exit_timestamp, 100);
                assert_eq!(trade.is_long, is_long);
                assert_close(trade.lot_size, lots);
                assert_close(trade.exit_price, exit);
                assert_close(trade.pnl, pnl);
            }
            assert_close(broker.cash, expected_cash);
            // A second scan must not settle a closed position twice.
            broker.check_sl_tp(&bar).unwrap();
            assert_eq!(broker.trade_history.len(), expected_trades.len());
            assert_close(broker.cash, expected_cash);
            broker.close_all(1.1, 101).unwrap();
            assert_close(
                broker.cash - broker.initial_cash,
                broker.trade_history.iter().map(|trade| trade.pnl).sum(),
            );
        }
    }

    #[test]
    fn batch_sl_tp_all_triggered_preserves_settlement_and_stop_precedence() {
        check_batch_exits(&[1, 2, 3, 1, 2, 3]);
    }

    #[test]
    fn batch_sl_tp_none_triggered_preserves_positions() {
        check_batch_exits(&[0, 0, 0, 0]);
        check_batch_exits(&[]);
    }

    #[test]
    fn batch_sl_tp_interleaved_preserves_survivors_and_settlement_order() {
        check_batch_exits(&[0, 1, 0, 2, 3, 0, 1, 0, 2, 0]);
    }

    #[test]
    fn buy_then_close_all_computes_pnl() {
        let mut broker = test_broker(0.0, 0.0);
        broker.buy(1.1000, 1.0, 0, None, None);
        broker.close_all(1.1050, 1).unwrap();

        // (exit - entry) * lot_size * contract_size = (1.1050 - 1.1000) * 1.0 * 100_000 = 500.0
        assert_close(broker.cash, 10_000.0 + 500.0);
        assert_eq!(broker.trade_history.len(), 1);
        assert_close(broker.trade_history[0].pnl, 500.0);
    }

    #[test]
    fn sell_then_close_all_computes_pnl() {
        let mut broker = test_broker(0.0, 0.0);
        broker.sell(1.1000, 1.0, 0, None, None);
        broker.close_all(1.0950, 1).unwrap();

        // short profits when price falls: (entry - exit) * lot_size * contract_size = 500.0
        assert_close(broker.cash, 10_000.0 + 500.0);
    }

    #[test]
    fn commission_deducted_on_open_and_close() {
        let mut broker = test_broker(7.0, 0.0); // $7 per lot
        broker.buy(1.1000, 1.0, 0, None, None);
        assert_eq!(broker.cash, 10_000.0 - 7.0); // charged immediately on open

        broker.close_all(1.1000, 1).unwrap(); // same price as entry, so zero price PnL
        assert_eq!(broker.cash, 10_000.0 - 7.0 - 7.0); // commission charged again on close
        assert_eq!(broker.trade_history[0].pnl, -14.0);
        assert_close(
            broker.cash - broker.initial_cash,
            broker.trade_history.iter().map(|trade| trade.pnl).sum(),
        );
    }

    #[test]
    fn flat_round_trips_pay_one_full_spread_and_both_commissions() {
        for (is_long, commission) in [(true, 0.0), (false, 0.0), (true, 7.0), (false, 7.0)] {
            let mut broker = test_broker(commission, 0.0001);
            if is_long {
                broker.buy(1.1000, 1.0, 0, None, None);
            } else {
                broker.sell(1.1000, 1.0, 0, None, None);
            }
            let expected_entry = if is_long { 1.10005 } else { 1.09995 };
            let expected_exit = if is_long { 1.09995 } else { 1.10005 };
            assert_close(broker.positions[0].entry_price, expected_entry);
            assert_close(broker.cash, 10_000.0 - commission);
            // $10 spread + entry commission; exit commission is not yet paid.
            assert_close(broker.equity(1.1000), 9_990.0 - commission);

            broker.close_all(1.1000, 1).unwrap();
            assert_close(broker.trade_history[0].exit_price, expected_exit);
            assert_close(broker.trade_history[0].pnl, -10.0 - 2.0 * commission);
            assert_close(broker.cash, 9_990.0 - 2.0 * commission);
            assert_close(broker.equity(1.1000), broker.cash);
        }
    }

    #[test]
    fn partial_and_individual_closes_reconcile_spread_and_conversion() {
        for is_long in [true, false] {
            let mut broker = Broker::new(10_000.0, 7.0, 0.0001, 100_000.0, 1.27);
            if is_long {
                broker.buy(1.1000, 1.0, 0, None, None);
            } else {
                broker.sell(1.1000, 1.0, 0, None, None);
            }
            assert_close(broker.equity(1.1000), 9_980.3);
            broker.close_partial(0, 0.4, 1.1000, 1).unwrap();
            assert_close(broker.trade_history[0].pnl, -10.68);
            broker.close_position(0, 1.1000, 2).unwrap();
            assert_close(broker.trade_history[1].pnl, -16.02);
            assert_close(broker.cash, 9_973.3);
            assert_close(
                broker.cash - broker.initial_cash,
                broker.trade_history.iter().map(|trade| trade.pnl).sum(),
            );
        }
    }

    #[test]
    fn midpoint_stop_and_target_exits_use_closing_bid_or_ask() {
        for is_long in [true, false] {
            for use_stop in [true, false] {
                let mut broker = test_broker(0.0, 0.0001);
                let level = if is_long == use_stop { 1.0950 } else { 1.1050 };
                let sl = use_stop.then_some(level);
                let tp = (!use_stop).then_some(level);
                if is_long {
                    broker.buy(1.1000, 1.0, 0, sl, tp);
                } else {
                    broker.sell(1.1000, 1.0, 0, sl, tp);
                }
                broker
                    .check_sl_tp(&Bar::new(1, level, level, level, level, 0.0))
                    .unwrap();
                assert!(broker.positions.is_empty());
                let exit = if is_long {
                    level - 0.00005
                } else {
                    level + 0.00005
                };
                assert_close(broker.trade_history[0].exit_price, exit);
                assert_close(
                    broker.trade_history[0].pnl,
                    if use_stop { -510.0 } else { 490.0 },
                );
            }
        }
    }

    #[test]
    fn long_position_closes_at_stop_loss_not_bar_close() {
        let mut broker = test_broker(0.0, 0.0);
        broker.buy(1.1000, 1.0, 0, Some(1.0950), None);

        // bar's low dips through the stop, but closes well above it
        let bar = Bar::new(1, 1.1100, 1.1100, 1.0900, 1.1080, 0.0);
        broker.check_sl_tp(&bar).unwrap();

        assert_eq!(broker.positions.len(), 0);
        assert_eq!(broker.trade_history[0].exit_price, 1.0950); // filled at SL, not bar.close
    }

    #[test]
    fn long_position_stays_open_when_sl_tp_not_hit() {
        let mut broker = test_broker(0.0, 0.0);
        broker.buy(1.1000, 1.0, 0, Some(1.0950), Some(1.1200));

        let bar = Bar::new(1, 1.1020, 1.1050, 1.1010, 1.1030, 0.0); // stays inside range
        broker.check_sl_tp(&bar).unwrap();

        assert_eq!(broker.positions.len(), 1);
    }

    #[test]
    fn short_position_closes_at_stop_loss() {
        let mut broker = test_broker(0.0, 0.0);
        broker.sell(1.1000, 1.0, 0, Some(1.1050), None);

        // stop loss sits above entry for a short; bar's high pokes through it
        let bar = Bar::new(1, 1.1020, 1.1080, 1.1010, 1.1030, 0.0);
        broker.check_sl_tp(&bar).unwrap();

        assert_eq!(broker.positions.len(), 0);
        assert_eq!(broker.trade_history[0].exit_price, 1.1050);
    }

    #[test]
    fn close_position_closes_only_the_matching_id() {
        let mut broker = test_broker(0.0, 0.0);
        broker.buy(1.1000, 1.0, 0, None, None); // id 0
        broker.buy(1.2000, 1.0, 0, None, None); // id 1

        broker.close_position(0, 1.1050, 1).unwrap();

        assert_eq!(broker.positions.len(), 1);
        assert_eq!(broker.positions[0].id, 1); // id 1 left untouched
        assert_eq!(broker.trade_history.len(), 1);
        assert_close(broker.trade_history[0].pnl, 500.0); // (1.1050 - 1.1000) * 1.0 * 100_000
    }

    #[test]
    fn close_partial_books_half_and_leaves_the_rest_open() {
        let mut broker = test_broker(0.0, 0.0);
        broker.buy(1.1000, 1.0, 0, None, None);

        broker.close_partial(0, 0.4, 1.1050, 1).unwrap();

        // 0.4 lots booked: (1.1050 - 1.1000) * 0.4 * 100_000 = 200.0
        assert_close(broker.cash, 10_000.0 + 200.0);
        assert_eq!(broker.trade_history.len(), 1);
        assert_close(broker.trade_history[0].lot_size, 0.4);
        // 0.6 lots still riding, at the original entry
        assert_eq!(broker.positions.len(), 1);
        assert_close(broker.positions[0].lot_size, 0.6);
        assert_close(broker.positions[0].entry_price, 1.1000);
    }

    #[test]
    fn closing_partially_twice_matches_closing_once() {
        let mut scaled_out = test_broker(0.0, 0.0);
        scaled_out.buy(1.1000, 1.0, 0, None, None);
        scaled_out.close_partial(0, 0.5, 1.1050, 1).unwrap();
        scaled_out.close_partial(0, 0.5, 1.1050, 1).unwrap();

        let mut all_at_once = test_broker(0.0, 0.0);
        all_at_once.buy(1.1000, 1.0, 0, None, None);
        all_at_once.close_all(1.1050, 1).unwrap();

        assert_close(scaled_out.cash, all_at_once.cash);
        assert_eq!(scaled_out.positions.len(), 0);
    }

    #[test]
    fn close_partial_charges_commission_only_on_the_lots_closed() {
        let mut broker = test_broker(10.0, 0.0); // $10 per lot
        broker.buy(1.1000, 1.0, 0, None, None);
        assert_close(broker.cash, 10_000.0 - 10.0); // entry: full 1.0 lot

        broker.close_partial(0, 0.25, 1.1000, 1).unwrap(); // flat price, so cost only
        assert_close(broker.cash, 10_000.0 - 10.0 - 2.5); // exit: 0.25 lot only
        assert_close(broker.trade_history[0].pnl, -5.0); // both legs of 0.25 lot
    }

    #[test]
    fn close_partial_beyond_the_position_size_closes_it_outright() {
        let mut broker = test_broker(0.0, 0.0);
        broker.buy(1.1000, 0.5, 0, None, None);

        broker.close_partial(0, 99.0, 1.1050, 1).unwrap();

        assert_eq!(broker.positions.len(), 0);
        assert_close(broker.trade_history[0].lot_size, 0.5); // billed for 0.5, not 99
    }

    #[test]
    fn close_partial_ignores_zero_and_unknown_ids() {
        let mut broker = test_broker(0.0, 0.0);
        broker.buy(1.1000, 1.0, 0, None, None);

        broker.close_partial(0, 0.0, 1.1050, 1).unwrap(); // zero lots
        broker.close_partial(99, 0.5, 1.1050, 1).unwrap(); // no such position

        assert_eq!(broker.trade_history.len(), 0);
        assert_close(broker.cash, 10_000.0);
        assert_close(broker.positions[0].lot_size, 1.0);
    }

    #[test]
    fn update_sl_moves_the_stop_and_the_new_one_is_what_fills() {
        let mut broker = test_broker(0.0, 0.0);
        broker.buy(1.1000, 1.0, 0, Some(1.0950), None);

        // price ran up, so trail the stop to lock in a profit
        assert!(broker.update_sl(0, 1.1020));
        assert_eq!(broker.positions[0].stop_loss, Some(1.1020));

        // this bar dips to 1.1010: through the new stop, nowhere near the old one
        broker
            .check_sl_tp(&Bar::new(1, 1.1050, 1.1060, 1.1010, 1.1040, 0.0))
            .unwrap();

        assert_eq!(broker.positions.len(), 0);
        assert_eq!(broker.trade_history[0].exit_price, 1.1020);
        assert_close(broker.trade_history[0].pnl, 200.0); // (1.1020 - 1.1000) * 100_000
    }

    #[test]
    fn update_sl_reports_an_unknown_id() {
        let mut broker = test_broker(0.0, 0.0);
        assert!(!broker.update_sl(42, 1.0950));
    }

    #[test]
    fn update_sl_survives_a_partial_close() {
        let mut broker = test_broker(0.0, 0.0);
        broker.buy(1.1000, 1.0, 0, Some(1.0950), None);
        broker.close_partial(0, 0.5, 1.1050, 1).unwrap();

        // the remainder keeps the same id, so it is still addressable
        assert!(broker.update_sl(0, 1.1020));
        assert_eq!(broker.positions[0].stop_loss, Some(1.1020));
    }

    #[test]
    fn equity_includes_unrealized_pnl() {
        let mut broker = test_broker(0.0, 0.0);
        broker.buy(1.1000, 1.0, 0, None, None);

        // price moved up 50 pips, position still open (not closed)
        assert_close(broker.equity(1.1050), 10_000.0 + 500.0);
    }

    #[test]
    fn ambiguous_bars_choose_stop_for_longs_and_shorts_including_exact_touches() {
        for is_long in [true, false] {
            for exact_touch in [true, false] {
                let mut broker = test_broker(7.0, 0.0001);
                let (stop, target) = if is_long { (1.09, 1.11) } else { (1.11, 1.09) };
                if is_long {
                    broker.buy(1.1, 1.0, 0, Some(stop), Some(target));
                } else {
                    broker.sell(1.1, 1.0, 0, Some(stop), Some(target));
                }
                let (high, low) = if exact_touch {
                    (1.11, 1.09)
                } else {
                    (1.12, 1.08)
                };
                broker
                    .check_sl_tp(&Bar::new(1, 1.1, high, low, 1.1, 0.0))
                    .unwrap();

                assert!(broker.positions.is_empty());
                assert_eq!(broker.trade_history.len(), 1);
                let trade = &broker.trade_history[0];
                assert_close(
                    trade.exit_price,
                    if is_long {
                        stop - 0.00005
                    } else {
                        stop + 0.00005
                    },
                );
                assert_close(trade.pnl, -1024.0);
                assert_close(broker.cash, 8976.0);
                assert_eq!(trade.exit_timestamp, 1);
            }
        }
    }

    #[test]
    fn stops_at_or_beyond_open_fill_at_open_even_if_price_recovers() {
        for is_long in [true, false] {
            for exact_touch in [true, false] {
                for recovers in [true, false] {
                    for spread in [0.0, 0.0001] {
                        let mut broker = Broker::new(10_000.0, 7.0, spread, 100_000.0, 1.27);
                        let (stop, target, gap) = if is_long {
                            (1.09, 1.11, 1.08)
                        } else {
                            (1.11, 1.09, 1.12)
                        };
                        let open = if exact_touch { stop } else { gap };
                        if is_long {
                            broker.buy(1.1, 1.0, 0, Some(stop), Some(target));
                        } else {
                            broker.sell(1.1, 1.0, 0, Some(stop), Some(target));
                        }
                        // Recovery can touch the target later, after the opening stop fill.
                        let bar = if recovers {
                            Bar::new(1, open, 1.12, 1.08, 1.1, 0.0)
                        } else {
                            Bar::new(1, open, open, open, open, 0.0)
                        };
                        broker.check_sl_tp(&bar).unwrap();
                        assert!(broker.positions.is_empty());
                        assert_eq!(broker.trade_history.len(), 1);
                        let trade = &broker.trade_history[0];
                        let exit = open + if is_long { -spread / 2.0 } else { spread / 2.0 };
                        let loss = if exact_touch { 1000.0 } else { 2000.0 };
                        assert_close(trade.exit_price, exit);
                        assert_close(trade.pnl, (-loss - spread * 100_000.0) * 1.27 - 14.0);
                        assert_close(broker.cash - 10_000.0, trade.pnl);
                        assert_eq!(trade.exit_timestamp, 1);
                    }
                }
            }
        }
    }

    #[test]
    fn targets_at_or_beyond_open_fill_before_a_later_stop() {
        for is_long in [true, false] {
            for exact_touch in [true, false] {
                for reverses in [true, false] {
                    for spread in [0.0, 0.0001] {
                        let mut broker = Broker::new(10_000.0, 7.0, spread, 100_000.0, 1.27);
                        let (stop, target, gap) = if is_long {
                            (1.09, 1.11, 1.12)
                        } else {
                            (1.11, 1.09, 1.08)
                        };
                        let open = if exact_touch { target } else { gap };
                        if is_long {
                            broker.buy(1.1, 1.0, 0, Some(stop), Some(target));
                        } else {
                            broker.sell(1.1, 1.0, 0, Some(stop), Some(target));
                        }
                        let bar = if reverses {
                            Bar::new(1, open, 1.12, 1.08, 1.1, 0.0)
                        } else {
                            Bar::new(1, open, open, open, open, 0.0)
                        };
                        broker.check_sl_tp(&bar).unwrap();
                        assert!(broker.positions.is_empty());
                        assert_eq!(broker.trade_history.len(), 1);
                        let trade = &broker.trade_history[0];
                        let exit = open + if is_long { -spread / 2.0 } else { spread / 2.0 };
                        let profit = if exact_touch { 1000.0 } else { 2000.0 };
                        assert_close(trade.exit_price, exit);
                        assert_close(trade.pnl, (profit - spread * 100_000.0) * 1.27 - 14.0);
                        assert_close(broker.cash - 10_000.0, trade.pnl);
                        assert_eq!(trade.exit_timestamp, 1);
                    }
                }
            }
        }
    }

    #[test]
    fn opening_bid_or_ask_crossing_a_level_does_not_trigger_a_midpoint_exit() {
        for is_long in [true, false] {
            for use_stop in [true, false] {
                let mut broker = test_broker(7.0, 0.0001);
                let level = if is_long == use_stop { 1.09 } else { 1.11 };
                // A bid/ask crosses the level while the midpoint remains inside it.
                let open = level
                    + if is_long == use_stop {
                        0.00001
                    } else {
                        -0.00001
                    };
                let sl = use_stop.then_some(level);
                let tp = (!use_stop).then_some(level);
                if is_long {
                    broker.buy(1.1, 1.0, 0, sl, tp);
                } else {
                    broker.sell(1.1, 1.0, 0, sl, tp);
                }
                broker
                    .check_sl_tp(&Bar::new(1, open, open, open, open, 0.0))
                    .unwrap();
                assert_eq!(broker.positions.len(), 1);
                assert!(broker.trade_history.is_empty());
                assert_close(broker.cash, 9993.0);
            }
        }
    }
}
