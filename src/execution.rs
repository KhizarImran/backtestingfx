use crate::broker::Broker;
use crate::margin::MarginError;
use crate::types::Bar;

#[derive(Clone, Copy)]
pub enum MarketFill {
    NextOpen,
    PreviousClose,
}

/// Opt in to the reference market-order timeline with FX sizing and costs.
#[derive(Clone, Copy)]
pub struct ExecutionTiming {
    pub market_fill: MarketFill,
    pub finalize_trades: bool,
}

/// Entry order for the reference broker. Signed size is units or a fraction of buying power.
#[derive(Debug, Clone, Copy)]
pub struct ReferenceOrder {
    pub size: f64,
    pub limit: Option<f64>,
    pub stop: Option<f64>,
    pub stop_loss: Option<f64>,
    pub take_profit: Option<f64>,
}

impl ReferenceOrder {
    pub(crate) fn fill(&mut self, bar: &Bar, market: (f64, i64)) -> Option<(f64, i64)> {
        let buy = self.size > 0.0;
        let trigger = self.stop;
        if let Some(stop) = trigger {
            if (buy && bar.high < stop) || (!buy && bar.low > stop) {
                return None;
            }
            self.stop = None;
        }

        if let Some(limit) = self.limit {
            if buy {
                return (bar.low <= limit && trigger.is_none_or(|stop| stop < limit))
                    .then_some((limit.min(trigger.unwrap_or(bar.open)), bar.timestamp));
            }
            return (bar.high >= limit && trigger.is_none_or(|stop| stop > limit))
                .then_some((limit.max(trigger.unwrap_or(bar.open)), bar.timestamp));
        }
        if let Some(stop) = trigger {
            let price = if buy { market.0.max(stop) } else { market.0.min(stop) };
            return Some((price, bar.timestamp));
        }
        Some(market)
    }
}

impl ExecutionTiming {
    pub(crate) fn begin(
        self,
        broker: &mut Broker,
        previous: &Bar,
        current: &Bar,
    ) -> Result<(), MarginError> {
        let fill = match self.market_fill {
            MarketFill::NextOpen => (current.open, current.timestamp),
            MarketFill::PreviousClose => (previous.close, previous.timestamp),
        };
        broker.process_market_orders(current, fill)
    }

    pub(crate) fn finish(
        self,
        broker: &mut Broker,
        data: &[Bar],
        start: usize,
        equity: &mut [f64],
    ) -> Result<(), MarginError> {
        if start < data.len() {
            let last_index = data.len() - 1;
            let last = &data[last_index];
            if self.finalize_trades && broker.is_active() {
                broker.queue_finalization();
                self.begin(broker, &data[last_index - 1], last)?;
                equity[last_index + 1] = broker.end_bar(last)?;
            }
            // The reference backfills bars skipped before the first broker tick.
            let first_mark = equity[start + 1];
            equity[1..=start].fill(first_mark);
        }
        broker.finish_market_orders();
        Ok(())
    }
}
