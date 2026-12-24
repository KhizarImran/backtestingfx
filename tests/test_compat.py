import unittest
import warnings
from importlib.util import find_spec
from unittest.mock import patch

import numpy as np
import pandas as pd

try:
    import backtesting as reference
    from backtesting.lib import crossover
except ImportError:
    reference = None

from backtestingfx import compat
from backtestingfx import lib as fxlib


def sma(values, window):
    return pd.Series(values).rolling(window).mean()


class SmaCross:
    fast = 2
    slow = 4
    quantity = 1

    def init(self):
        self.fast_sma = self.I(sma, self.data.Close, self.fast)
        self.slow_sma = self.I(sma, self.data.Close, self.slow)
        self.trace = []
        self.entries = []

    def next(self):
        self.trace.append((len(self.data), len(self.fast_sma), self.position.size))
        for trade in self.trades:
            entry = (trade.size, trade.entry_bar, trade.entry_price)
            if entry not in self.entries:
                self.entries.append(entry)
        if crossover(self.fast_sma, self.slow_sma) and not self.position:
            self.buy(size=self.quantity)
        elif crossover(self.slow_sma, self.fast_sma):
            self.position.close()


class FxSmaCross(SmaCross, compat.Strategy):
    pass


if reference is not None:
    class ReferenceSmaCross(SmaCross, reference.Strategy):
        pass


def market_data():
    prices = [10, 8, 7, 8, 11, 14, 16, 17, 16, 14, 12, 10, 9,
              8, 10, 13, 16, 22, 24, 23, 20, 18, 16, 14, 12]
    close = pd.Series(prices, index=pd.date_range("2026-01-01", periods=len(prices), freq="D"))
    return pd.DataFrame({"Open": close + .25, "High": close + 1,
                         "Low": close - 1, "Close": close})


@unittest.skipIf(reference is None, "comparison requires backtesting==0.6.6")
class CompatibilityTest(unittest.TestCase):
    def assert_matches(self, fx, upstream):
        pd.testing.assert_index_equal(fx.index, upstream.index)
        for name in fx.index[:-3]:
            if pd.isna(upstream[name]):
                self.assertTrue(pd.isna(fx[name]))
            elif isinstance(upstream[name], (pd.Timestamp, pd.Timedelta)):
                self.assertEqual(fx[name], upstream[name])
            else:
                self.assertAlmostEqual(fx[name], upstream[name], msg=name)
        self.assertEqual(fx["_strategy"].entries, upstream["_strategy"].entries)
        self.assertEqual(fx["_strategy"].trace, upstream["_strategy"].trace)
        pd.testing.assert_frame_equal(fx["_trades"], upstream["_trades"])
        pd.testing.assert_frame_equal(fx["_equity_curve"], upstream["_equity_curve"])
        self.assertGreater(fx["# Trades"], 0)

    def test_same_strategy_body_runs_on_both_backends(self):
        self.assertEqual(reference.__version__, "0.6.6")
        args = {"slow": 5, "quantity": 3}
        fx = compat.Backtest(market_data(), FxSmaCross).run(**args)
        upstream = reference.Backtest(market_data(), ReferenceSmaCross).run(**args)
        self.assert_matches(fx, upstream)
        self.assertEqual(fx["_strategy"].trace[0][:2], (6, 6))
        self.assertTrue(all(size == 3 for size, *_ in fx["_strategy"].entries))

    def test_short_trade_partial_close_and_finalization(self):
        class PartialClose:
            def next(self):
                if len(self.data) == 2:
                    self.sell(size=3)
                if len(self.data) == 3:
                    self.trades[0].close(portion=.5)

        class FxShort(PartialClose, compat.Strategy):
            pass

        class ReferenceShort(PartialClose, reference.Strategy):
            def init(self):
                pass

        for trade_on_close in (False, True):
            with self.subTest(trade_on_close=trade_on_close):
                kwargs = {"finalize_trades": True, "trade_on_close": trade_on_close}
                fx = compat.Backtest(market_data(), FxShort, **kwargs).run()
                upstream = reference.Backtest(market_data(), ReferenceShort, **kwargs).run()
                self.assertEqual(fx["# Trades"], 2)
                self.assertEqual(fx["# Trades"], upstream["# Trades"])
                self.assertAlmostEqual(fx["Equity Final [$]"], upstream["Equity Final [$]"])
                pd.testing.assert_frame_equal(fx["_trades"], upstream["_trades"], check_dtype=False)
                pd.testing.assert_frame_equal(fx["_equity_curve"], upstream["_equity_curve"])

    def test_same_parameter_grid_runs_on_both_backends(self):
        args = {"quantity": [1, 3], "slow": [4, 5], "maximize": "Equity Final [$]"}
        fx = compat.Backtest(market_data(), FxSmaCross).optimize(**args)
        upstream = reference.Backtest(market_data(), ReferenceSmaCross).optimize(**args)
        self.assert_matches(fx, upstream)
        self.assertEqual(fx["_strategy"].quantity, upstream["_strategy"].quantity)
        self.assertEqual(fx["_strategy"].slow, upstream["_strategy"].slow)

    def test_constrained_sampled_grid_returns_reference_heatmap(self):
        options = {
            "quantity": [1, 2, 3], "slow": [4, 5, 6], "max_tries": .7,
            "constraint": lambda p: p.quantity != p["slow"] - 3,
            "maximize": lambda stats: stats["Equity Final [$]"] - stats["# Trades"],
            "return_heatmap": True, "random_state": 42,
        }
        fx, fx_heatmap = compat.Backtest(market_data(), FxSmaCross).optimize(**options)
        upstream, upstream_heatmap = reference.Backtest(market_data(), ReferenceSmaCross).optimize(**options)
        pd.testing.assert_series_equal(fx_heatmap, upstream_heatmap)
        self.assert_matches(fx, upstream)

    @unittest.skipUnless(find_spec("sambo"), "SAMBO comparison requires the sambo extra")
    def test_seeded_constrained_sambo_matches_reference(self):
        def objective(stats):
            # Losses vary with every parameter here; profits net to zero on this fixture.
            return 10_000 - stats["Equity Final [$]"] + len(stats["_trades"])

        options = {
            "method": "sambo", "quantity": [1, 6], "slow": [4, 8], "fast": [2, 3],
            "maximize": objective, "constraint": lambda p: p.quantity <= p["slow"] - 2,
            "max_tries": 24, "random_state": 42,
            "return_heatmap": True, "return_optimization": True,
        }
        fx, fx_heatmap, fx_raw = compat.Backtest(market_data(), FxSmaCross).optimize(**options)
        upstream, heatmap, raw = reference.Backtest(market_data(), ReferenceSmaCross).optimize(**options)
        self.assert_matches(fx, upstream)
        pd.testing.assert_series_equal(fx_heatmap, heatmap)
        self.assertIs(type(fx_raw), type(raw))
        self.assertEqual(fx_raw.nfev, raw.nfev)
        np.testing.assert_array_equal(fx_raw.x, raw.x)
        np.testing.assert_array_equal(fx_raw.xv, raw.xv)
        np.testing.assert_allclose(fx_raw.funv, raw.funv)
        self.assertAlmostEqual(fx_raw.fun, -objective(fx))
        self.assertTrue(all(quantity <= slow - 2 for quantity, slow, _ in fx_raw.xv))
        self.assertTrue(any(1 < quantity < 6 for quantity, *_ in fx_raw.xv))
        self.assertGreater(len(set(fx_raw.funv)), 3)

    @unittest.skipUnless(find_spec("sambo"), "SAMBO comparison requires the sambo extra")
    def test_sambo_fractional_budget_and_undefined_scores(self):
        class NoTrades:
            quantity = 1

            def init(self):
                pass

            def next(self):
                pass

        class FxNoTrades(NoTrades, compat.Strategy):
            pass

        class ReferenceNoTrades(NoTrades, reference.Strategy):
            pass

        options = {"method": "sambo", "quantity": list(range(1, 21)), "max_tries": .5,
                   "constraint": lambda p: p.quantity % 2 == 0, "random_state": 7,
                   "return_optimization": True}
        fx, fx_raw = compat.Backtest(market_data(), FxNoTrades).optimize(**options)
        upstream, raw = reference.Backtest(market_data(), ReferenceNoTrades).optimize(**options)
        self.assertEqual(fx["_strategy"].quantity, upstream["_strategy"].quantity)
        pd.testing.assert_series_equal(fx.iloc[:-3], upstream.iloc[:-3], check_series_type=False)
        self.assertEqual(fx_raw.nfev, raw.nfev)
        np.testing.assert_array_equal(fx_raw.xv, raw.xv)
        np.testing.assert_array_equal(fx_raw.funv, np.zeros_like(raw.funv))

    def test_no_trades_with_datetime_and_period_labels(self):
        class NoTrades(reference.Strategy):
            def init(self):
                pass

            def next(self):
                pass

        for data in (market_data().iloc[:1], market_data().reset_index(drop=True)):
            with self.subTest(index=data.index):
                with warnings.catch_warnings():
                    warnings.simplefilter("ignore", UserWarning)
                    fx = compat.Backtest(data, compat.Strategy).run()
                    upstream = reference.Backtest(data, NoTrades).run()
                pd.testing.assert_series_equal(fx.iloc[:-3], upstream.iloc[:-3], check_series_type=False)
                pd.testing.assert_frame_equal(fx["_trades"], upstream["_trades"])
                pd.testing.assert_frame_equal(fx["_equity_curve"], upstream["_equity_curve"])

    def test_fractional_size_uses_fill_price_and_current_marks(self):
        class ScaleIn:
            def init(self):
                self.sizes = []

            def next(self):
                self.sizes.append(self.position.size)
                if len(self.data) == 2:
                    self.order = self.buy()
                if len(self.data) == 3:
                    self.buy(size=.5)
                if len(self.data) == 4:
                    self.buy(size=10000)
                if len(self.data) == 5:
                    self.position.close()

        class FxScaleIn(ScaleIn, compat.Strategy):
            pass

        class ReferenceScaleIn(ScaleIn, reference.Strategy):
            pass

        for margin in (1., .4):
            options = {"cash": 100, "margin": margin}
            with self.subTest(margin=margin), self.assertWarnsRegex(UserWarning, "insufficient margin"):
                fx = compat.Backtest(market_data(), FxScaleIn, **options).run()
            with self.assertWarnsRegex(UserWarning, "insufficient margin"):
                upstream = reference.Backtest(market_data(), ReferenceScaleIn, **options).run()
            self.assertEqual(fx["_strategy"].sizes, upstream["_strategy"].sizes)
            self.assertEqual(fx["_strategy"].order.size, upstream["_strategy"].order.size)
            for key in ("Equity Final [$]", "Return [%]", "# Trades"):
                self.assertAlmostEqual(fx[key], upstream[key])
            pd.testing.assert_frame_equal(fx["_trades"], upstream["_trades"])
            pd.testing.assert_frame_equal(fx["_equity_curve"], upstream["_equity_curve"])

    def test_insolvency_halts_callbacks_and_zeros_equity(self):
        class Fall:
            def init(self):
                self.callbacks = []

            def next(self):
                self.callbacks.append(len(self.data))
                if len(self.data) == 2:
                    self.buy(size=10)

        class FxFall(Fall, compat.Strategy):
            pass

        class ReferenceFall(Fall, reference.Strategy):
            pass

        prices = pd.Series([10, 10, 10, 4, 10], index=pd.date_range("2026-01-01", periods=5))
        data = pd.DataFrame({field: prices for field in ("Open", "High", "Low", "Close")})
        options = {"cash": 50, "margin": .4}
        fx = compat.Backtest(data, FxFall, **options).run()
        upstream = reference.Backtest(data, ReferenceFall, **options).run()
        self.assertEqual(fx["_strategy"].callbacks, upstream["_strategy"].callbacks)
        self.assertEqual(fx["Equity Final [$]"], upstream["Equity Final [$]"])
        self.assertEqual(fx["# Trades"], upstream["# Trades"])
        pd.testing.assert_frame_equal(fx["_trades"], upstream["_trades"], check_dtype=False)
        pd.testing.assert_frame_equal(fx["_equity_curve"], upstream["_equity_curve"])

    def test_netting_hedging_and_exclusive_market_orders(self):
        class Switch:
            def init(self):
                self.trace = []

            def next(self):
                self.trace.append((self.position.size, bool(self.position)))
                bar = len(self.data)
                if bar == 2:
                    self.buy(size=2)
                elif bar == 3:
                    self.buy(size=3)
                elif bar == 4:
                    self.sell(size=4)
                elif bar == 5:
                    self.sell(size=1)
                elif bar == 6:
                    self.buy(size=2)

        class FxSwitch(Switch, compat.Strategy):
            pass

        class ReferenceSwitch(Switch, reference.Strategy):
            pass

        for hedging, exclusive in ((False, False), (True, False), (False, True)):
            with self.subTest(hedging=hedging, exclusive_orders=exclusive):
                options = {"hedging": hedging, "exclusive_orders": exclusive, "finalize_trades": True}
                fx = compat.Backtest(market_data(), FxSwitch, **options).run()
                upstream = reference.Backtest(market_data(), ReferenceSwitch, **options).run()
                self.assertEqual(fx["_strategy"].trace, upstream["_strategy"].trace)
                pd.testing.assert_frame_equal(fx["_trades"], upstream["_trades"], check_dtype=False)
                pd.testing.assert_frame_equal(fx["_equity_curve"], upstream["_equity_curve"])

    def test_spread_and_fixed_relative_commission_with_partial_exits(self):
        class Costly:
            def init(self):
                pass

            def next(self):
                bar = len(self.data)
                if bar == 2:
                    self.buy(size=.7)
                elif bar == 3:
                    self.position.close(.5)
                elif bar == 5:
                    self.sell(size=2)
                elif bar == 6:
                    self.position.close()
                elif bar == 8:
                    self.sell(size=3)

        class FxCostly(Costly, compat.Strategy):
            pass

        class ReferenceCostly(Costly, reference.Strategy):
            pass

        for commission in (.02, (1.25, .02), (1.25, -.01)):
            with self.subTest(commission=commission):
                options = {"cash": 100, "spread": .02, "commission": commission, "finalize_trades": True}
                fx = compat.Backtest(market_data(), FxCostly, **options).run()
                upstream = reference.Backtest(market_data(), ReferenceCostly, **options).run()
                pd.testing.assert_frame_equal(fx["_trades"], upstream["_trades"], check_dtype=False)
                pd.testing.assert_frame_equal(fx["_equity_curve"], upstream["_equity_curve"])
                pd.testing.assert_series_equal(fx.iloc[:-3], upstream.iloc[:-3], check_series_type=False)

    def test_callable_commission_arguments_and_partial_exit_accounting(self):
        class ScaleOut:
            def init(self):
                pass

            def next(self):
                action = len(self.data)
                if action == 2:
                    self.buy(size=.7)
                elif action in (3, 7):
                    self.position.close(.5)
                elif action == 4:
                    self.position.close()
                elif action == 6:
                    self.sell(size=5)

        class FxScaleOut(ScaleOut, compat.Strategy):
            pass

        class ReferenceScaleOut(ScaleOut, reference.Strategy):
            pass

        def run(backtest, strategy):
            calls = []

            def commission(size, price):
                calls.append((size, price))
                # Side dependence and state make wrong signs or extra calls observable.
                return size * price * .004 + len(calls) * .01

            result = backtest(market_data(), strategy, cash=100, spread=.02,
                              commission=commission, finalize_trades=True).run()
            return result, calls

        fx, fx_calls = run(compat.Backtest, FxScaleOut)
        upstream, reference_calls = run(reference.Backtest, ReferenceScaleOut)
        self.assertEqual(fx_calls, reference_calls)
        self.assertEqual(len(fx_calls), 12)
        self.assertEqual([size for size, _ in fx_calls if size < 0], [-5, -5, -2, -2, -3, -3])
        self.assertEqual(fx["# Trades"], 4)
        pd.testing.assert_frame_equal(fx["_trades"], upstream["_trades"], check_dtype=False)
        pd.testing.assert_frame_equal(fx["_equity_curve"], upstream["_equity_curve"])
        pd.testing.assert_series_equal(fx.iloc[:-3], upstream.iloc[:-3], check_series_type=False)

    def test_callable_commission_errors_preserve_exception_and_allow_retry(self):
        class ScaleOut:
            def init(self):
                pass

            def next(self):
                if len(self.data) == 2:
                    self.sell(size=5)
                elif len(self.data) == 3:
                    self.position.close(.5)

        class FxScaleOut(ScaleOut, compat.Strategy):
            pass

        class ReferenceScaleOut(ScaleOut, reference.Strategy):
            pass

        class FeeError(Exception):
            pass

        # Affordability, open, partial exit (two calls), and final close (two calls).
        for fail_on in range(1, 7):
            with self.subTest(fail_on=fail_on):
                retries = []
                for backtest, strategy in ((compat.Backtest, FxScaleOut),
                                           (reference.Backtest, ReferenceScaleOut)):
                    calls = []
                    failure = FeeError("fee calculation failed")

                    def commission(size, price):
                        calls.append((size, price))
                        if len(calls) == fail_on:
                            raise failure
                        return abs(size) * price * .01

                    bt = backtest(market_data(), strategy, commission=commission, finalize_trades=True)
                    with self.assertRaises(FeeError) as caught:
                        bt.run()
                    self.assertIs(caught.exception, failure)
                    self.assertEqual(len(calls), fail_on)
                    retries.append(bt.run())
                fx, upstream = retries
                pd.testing.assert_frame_equal(fx["_trades"], upstream["_trades"], check_dtype=False)
                pd.testing.assert_frame_equal(fx["_equity_curve"], upstream["_equity_curve"])

    def test_stop_limit_waits_for_later_bar_and_orders_can_be_canceled(self):
        class Pending:
            def init(self):
                self.trace = []

            def next(self):
                bar = len(self.data)
                if bar == 2:
                    self.conditional = self.buy(size=2, stop=13, limit=11)
                    self.canceled = self.buy(size=2, limit=9)
                if bar == 3:
                    self.trace.append((self.conditional.stop, self.conditional in self.orders))
                    self.canceled.cancel()
                    self.trace.append(self.canceled in self.orders)
                if bar == 4:
                    self.trace.append((self.trades[0].entry_bar, self.trades[0].entry_price))
                    self.position.close()

        class FxPending(Pending, compat.Strategy):
            pass

        class ReferencePending(Pending, reference.Strategy):
            pass

        data = pd.DataFrame(
            [(10, 10, 10, 10), (12, 12, 12, 12), (12, 14, 10, 12),
             (10, 11, 8, 10), (12, 14, 11, 14), (14, 14, 14, 14)],
            columns=["Open", "High", "Low", "Close"],
            index=pd.date_range("2026-01-01", periods=6),
        )
        for trade_on_close in (False, True):
            fx = compat.Backtest(data, FxPending, trade_on_close=trade_on_close).run()
            upstream = reference.Backtest(data, ReferencePending, trade_on_close=trade_on_close).run()
            self.assertEqual(fx["_strategy"].trace, upstream["_strategy"].trace)
            pd.testing.assert_frame_equal(fx["_trades"], upstream["_trades"], check_dtype=False)
            pd.testing.assert_frame_equal(fx["_equity_curve"], upstream["_equity_curve"])

    def test_contingent_stop_can_be_changed_or_removed(self):
        class Brackets:
            def init(self):
                pass

            def next(self):
                if len(self.data) == 2:
                    self.buy(size=2, sl=8, tp=16)
                if len(self.data) == 3:
                    trade, = self.trades
                    trade.sl = 11
                    trade.tp = None

        class FxBrackets(Brackets, compat.Strategy):
            pass

        class ReferenceBrackets(Brackets, reference.Strategy):
            pass

        data = pd.DataFrame(
            [(10, 10, 10, 10), (12, 12, 12, 12), (13, 14, 12, 13),
             (10, 18, 8, 16), (16, 16, 16, 16)],
            columns=["Open", "High", "Low", "Close"],
            index=pd.date_range("2026-01-01", periods=5),
        )
        for trade_on_close in (False, True):
            fx = compat.Backtest(data, FxBrackets, trade_on_close=trade_on_close).run()
            upstream = reference.Backtest(data, ReferenceBrackets, trade_on_close=trade_on_close).run()
            self.assertEqual(fx["_trades"]["ExitPrice"].iloc[0], 10)
            pd.testing.assert_frame_equal(fx["_trades"], upstream["_trades"], check_dtype=False)
            pd.testing.assert_frame_equal(fx["_equity_curve"], upstream["_equity_curve"])

    def test_live_exit_orders_inspect_cancel_resize_and_disappear(self):
        class InspectExits:
            short = False
            close_at_market = False

            def init(self):
                self.trace = []

            def inspect(self):
                return [(order.size, order.limit, order.stop, order.sl, order.tp,
                         order.tag, order.is_contingent, order.parent_trade is self.trade)
                        for order in self.orders]

            def next(self):
                bar = len(self.data)
                if bar == 2:
                    if self.short:
                        self.sell(size=4, sl=15, tp=6, tag="entry")
                    else:
                        self.buy(size=4, sl=5, tp=14, tag="entry")
                elif bar == 3:
                    self.trade, = self.trades
                    self.stop, self.target = self.orders
                    self.trace.append(self.inspect())
                    self.trade.close(.5)
                    market, *_ = self.orders
                    self.trace.append(self.inspect())
                    market.cancel()
                    self.stop.cancel()
                    self.trace.append((market in self.orders, self.stop.is_contingent, self.trade.sl))
                    self.trade.sl = 13 if self.short else 7
                    self.replaced = self.orders[0]
                    self.trade.sl = 14 if self.short else 6
                    self.trade.close(.5)
                elif bar == 4:
                    self.trace.append(self.inspect())
                    self.trace.append(self.target is self.orders[-1])
                    if self.close_at_market:
                        self.trade.close()
                elif bar == 5:
                    self.trace.append((self.inspect(), self.target.parent_trade.exit_bar,
                                       self.target.is_contingent, self.replaced.is_contingent))

        class FxInspect(InspectExits, compat.Strategy):
            pass

        class ReferenceInspect(InspectExits, reference.Strategy):
            pass

        for short in (False, True):
            for close_at_market in (False, True):
                with self.subTest(short=short, close_at_market=close_at_market):
                    data = pd.DataFrame(
                        [(10, 11, 9, 10)] * 4 + [(10, 12, 5, 10) if short else (10, 15, 8, 10)],
                        columns=["Open", "High", "Low", "Close"],
                        index=pd.date_range("2026-01-01", periods=5),
                    )
                    params = {"short": short, "close_at_market": close_at_market}
                    fx = compat.Backtest(data, FxInspect).run(**params)
                    upstream = reference.Backtest(data, ReferenceInspect).run(**params)
                    self.assertEqual(fx["_strategy"].trace, upstream["_strategy"].trace)
                    self.assertEqual(fx["_strategy"].trace[-1], ([], 4, True, False))
                    pd.testing.assert_frame_equal(fx["_trades"], upstream["_trades"], check_dtype=False)
                    pd.testing.assert_frame_equal(fx["_equity_curve"], upstream["_equity_curve"])

    def test_unfilled_exit_orders_are_visible_after_run(self):
        class Hold:
            def init(self):
                pass

            def next(self):
                if len(self.data) == 2:
                    self.buy(size=1, sl=2, tp=30)

        class FxHold(Hold, compat.Strategy):
            pass

        class ReferenceHold(Hold, reference.Strategy):
            pass

        def run(backtest, strategy):
            with self.assertWarnsRegex(UserWarning, "trades remain open"):
                result = backtest(market_data(), strategy).run()
            active = result["_strategy"]
            snapshot = [(order.size, order.stop, order.limit, order.is_contingent,
                         order.parent_trade is active.trades[0]) for order in active.orders]
            _, target = active.orders
            target.cancel()
            return snapshot, len(active.orders), active.trades[0].tp, target.is_contingent

        self.assertEqual(run(compat.Backtest, FxHold), run(reference.Backtest, ReferenceHold))

    def test_multiple_parents_keep_live_brackets_in_queue_order(self):
        class ScaleIn:
            def init(self):
                self.trace = []

            def next(self):
                bar = len(self.data)
                if bar in (2, 3):
                    self.buy(size=1, sl=1, tp=30, tag=bar)
                if bar == 3:
                    self.buy(size=1, limit=3, tag="waiting")
                if bar == 4:
                    self.trace = [(o.tag, o.stop, o.limit) for o in self.orders]
                    self.position.close()

        class FxScaleIn(ScaleIn, compat.Strategy):
            pass

        class ReferenceScaleIn(ScaleIn, reference.Strategy):
            pass

        fx = compat.Backtest(market_data(), FxScaleIn).run()
        upstream = reference.Backtest(market_data(), ReferenceScaleIn).run()
        self.assertEqual(fx["_strategy"].trace, upstream["_strategy"].trace)

    def test_ambiguous_limit_bracket_waits_for_next_matching_bar(self):
        class Limits:
            def init(self):
                pass

            def next(self):
                if len(self.data) == 2:
                    self.buy(size=2, limit=10, sl=8, tp=14)

        class FxLimits(Limits, compat.Strategy):
            pass

        class ReferenceLimits(Limits, reference.Strategy):
            pass

        data = pd.DataFrame(
            [(12, 12, 12, 12), (12, 12, 12, 12), (12, 15, 7, 12), (7, 7, 7, 7)],
            columns=["Open", "High", "Low", "Close"],
            index=pd.date_range("2026-01-01", periods=4),
        )
        with self.assertWarnsRegex(UserWarning, "contingent SL/TP"):
            fx = compat.Backtest(data, FxLimits).run()
        with self.assertWarnsRegex(UserWarning, "contingent SL/TP"):
            upstream = reference.Backtest(data, ReferenceLimits).run()
        self.assertEqual(fx["_trades"]["ExitBar"].iloc[0], 3)
        pd.testing.assert_frame_equal(fx["_trades"], upstream["_trades"], check_dtype=False)
        pd.testing.assert_frame_equal(fx["_equity_curve"], upstream["_equity_curve"])

    def test_tag_and_retained_trade_survive_partial_and_full_close(self):
        class Tagged:
            def init(self):
                self.trace = []

            def next(self):
                if len(self.data) == 2:
                    self.buy(size=3, tag={"signal": "entry"})
                elif len(self.data) == 3:
                    self.saved, = self.trades
                    self.saved.close(.5)
                elif len(self.data) == 4:
                    self.trace.append((self.saved.size, self.saved.exit_time, len(self.closed_trades)))
                    self.saved.close()
                elif len(self.data) == 5:
                    self.trace.append((self.saved.size, self.saved.exit_time, len(self.closed_trades)))

        class FxTagged(Tagged, compat.Strategy):
            pass

        class ReferenceTagged(Tagged, reference.Strategy):
            pass

        fx = compat.Backtest(market_data(), FxTagged).run()
        upstream = reference.Backtest(market_data(), ReferenceTagged).run()
        self.assertEqual(fx["_strategy"].trace, upstream["_strategy"].trace)
        for name in ("tag", "exit_price", "exit_bar", "pl", "pl_pct", "value"):
            self.assertEqual(getattr(fx["_strategy"].saved, name), getattr(upstream["_strategy"].saved, name))
        pd.testing.assert_frame_equal(fx["_trades"], upstream["_trades"], check_dtype=False)

    def test_fractional_asset_and_signal_helpers(self):
        from backtesting.lib import FractionalBacktest, SignalStrategy

        class Signals:
            def init(self):
                super().init()
                size, exit = [0.] * len(self.data), [0.] * len(self.data)
                size[1], exit[4] = .7, 1.
                self.set_signal(size, exit)

        class FxSignals(Signals, fxlib.SignalStrategy):
            pass

        class ReferenceSignals(Signals, SignalStrategy):
            pass

        frame = market_data().assign(Volume=10)
        options = {"cash": 3, "fractional_unit": .01}
        fx = fxlib.FractionalBacktest(frame, FxSignals, **options).run()
        upstream = FractionalBacktest(frame, ReferenceSignals, **options).run()
        self.assertEqual(fx["# Trades"], 1)
        pd.testing.assert_frame_equal(fx["_trades"], upstream["_trades"], check_dtype=False)
        pd.testing.assert_frame_equal(fx["_equity_curve"], upstream["_equity_curve"])

    def test_compute_stats_on_trade_subset_with_risk_free_rate(self):
        from backtesting.lib import compute_stats

        frame = market_data()
        fx = compat.Backtest(frame, FxSmaCross).run()
        upstream = reference.Backtest(frame, ReferenceSmaCross).run()
        fx_stats = fxlib.compute_stats(stats=fx, data=frame, trades=fx["_trades"].iloc[:1],
                                       risk_free_rate=.02)
        upstream_stats = compute_stats(stats=upstream, data=frame, trades=upstream["_trades"].iloc[:1],
                                       risk_free_rate=.02)
        pd.testing.assert_series_equal(fx_stats.iloc[:-3], upstream_stats.iloc[:-3], check_series_type=False)
        pd.testing.assert_frame_equal(fx_stats["_equity_curve"], upstream_stats["_equity_curve"])

    def test_execution_sizing_matches_reference(self):
        class Sizing:
            side = "buy"

            def init(self):
                self.trace = []
                self.submitted = []

            def next(self):
                step = len(self.data)
                self.trace.append((self.position.size, self.equity))
                submit = getattr(self, self.side)
                if step == 2:
                    self.submitted.append(submit().size)
                    self.submitted.append(submit(size=1_000).size)
                    self.submitted.append(submit(size=.00001).size)
                if step == 3:
                    self.trades[0].close(.5)
                    self.submitted.append(submit(size=.5).size)
                if step == 5:
                    self.position.close()

        class FxSizing(Sizing, compat.Strategy):
            pass

        class ReferenceSizing(Sizing, reference.Strategy):
            pass

        prices = pd.DataFrame({
            "Open": [10, 10, 12, 10, 10, 11, 11],
            "High": [11, 11, 13, 12, 11, 12, 12],
            "Low": [9, 9, 10, 9, 9, 10, 10],
            "Close": [10, 10, 11, 11, 10, 11, 11],
        }, index=pd.date_range("2026-01-01", periods=7))
        for side in ("buy", "sell"):
            for costs in ({}, {"spread": .01, "commission": (1.25, .005), "margin": .25}):
                with self.subTest(side=side, costs=costs):
                    fx = compat.Backtest(prices, FxSizing, cash=500, **costs)
                    actual = fx.run(side=side)
                    stats = fx._engine._stats
                    with warnings.catch_warnings(record=True) as caught:
                        warnings.simplefilter("always")
                        expected = reference.Backtest(
                            prices, ReferenceSizing, cash=500, **costs,
                        ).run(side=side)
                    np.testing.assert_allclose(actual["_strategy"].trace, expected["_strategy"].trace)
                    self.assertEqual(actual["_strategy"].submitted, expected["_strategy"].submitted)
                    self.assertEqual(len(stats.order_rejections), 2)
                    self.assertEqual(sum("insufficient margin" in str(w.message) for w in caught), 2)
                    self.assertEqual(
                        [r.reason for r in stats.order_rejections], ["insufficient_margin"] * 2,
                    )
                    self.assertEqual(
                        [(r.price, r.lot_size, r.is_long) for r in stats.order_rejections],
                        [(12., 1_000, side == "buy"), (12., .00001, side == "buy")],
                    )
                    np.testing.assert_allclose(stats.equity, expected["_equity_curve"]["Equity"])
                    self.assertAlmostEqual(stats.final_cash, expected["_strategy"]._broker._cash)
                    np.testing.assert_allclose(
                        [(t.lot_size if t.is_long else -t.lot_size, t.entry_bar, t.exit_bar,
                          t.entry_price, t.exit_price, t.pnl) for t in stats.trades],
                        expected["_trades"][["Size", "EntryBar", "ExitBar",
                                             "EntryPrice", "ExitPrice", "PnL"]],
                    )



class ScopeTest(unittest.TestCase):
    def test_fraction_rounds_down_at_decimal_unit_boundary(self):
        class Half(compat.Strategy):
            def next(self):
                if len(self.data) == 2:
                    self.buy(size=.5)
                else:
                    self.filled_size = self.position.size

        prices = pd.DataFrame({column: [.1] * 3 for column in ("Open", "High", "Low", "Close")})
        result = compat.Backtest(prices, Half, cash=2, finalize_trades=True).run()
        self.assertEqual(result["_strategy"].filled_size, int(1. // .1))

    def test_grid_errors_and_unknown_objectives_reach_the_caller(self):
        class Failing(FxSmaCross):
            def init(self):
                if self.fast == 3:
                    raise RuntimeError("strategy failed")
                super().init()

        with self.assertRaisesRegex(RuntimeError, "strategy failed"):
            compat.Backtest(market_data(), Failing).optimize(fast=[1, 2, 3])
        with self.assertRaisesRegex(ValueError, "objective 'missing'"):
            compat.Backtest(market_data(), FxSmaCross).optimize(maximize="missing", fast=[1, 2])

    def test_multi_backtest_columns_match_single_runs(self):
        frames = [market_data(), market_data() * 2]
        combined = fxlib.MultiBacktest(frames, FxSmaCross).run(slow=5)
        for number, frame in enumerate(frames):
            single = compat.Backtest(frame, FxSmaCross).run(slow=5).iloc[:-3]
            pd.testing.assert_series_equal(combined[number], single, check_names=False,
                                           check_series_type=False)

    def test_parallel_runs_accept_values_that_cannot_be_pickled(self):
        class Local(compat.Strategy):
            should_buy = None

            def next(self):
                bar = len(self.data)
                if bar % 6 == 3 and (self.should_buy is None or self.should_buy(bar)):
                    self.buy(size=1)
                elif bar % 6 == 0:
                    self.position.close()

        frames = [market_data(), market_data() * 2]
        combined = fxlib.MultiBacktest(frames, Local, commission=lambda size, price: 0.0).run()
        self.assertEqual(combined.loc["# Trades"].tolist(), [4, 4])

        _, heatmap = compat.Backtest(market_data(), Local).optimize(
            should_buy=[lambda bar: bar < 6, lambda bar: bar < 12], maximize="# Trades", return_heatmap=True)
        self.assertEqual(heatmap.tolist(), [1, 2])

    def test_sambo_dependency_is_optional(self):
        bt = compat.Backtest(market_data(), FxSmaCross)
        with patch.dict("sys.modules", {"sambo": None}):
            with self.assertRaisesRegex(ImportError, "method='sambo' requires"):
                bt.optimize(method="sambo", fast=[1, 2])

    def test_invalid_options(self):
        for option in ("spread", "commission"):
            with self.subTest(option=option), self.assertRaisesRegex(ValueError, option):
                compat.Backtest(market_data(), compat.Strategy, **{option: 2.0})
        with self.assertRaisesRegex(ValueError, "margin"):
            compat.Backtest(market_data(), compat.Strategy, margin=2.0)
        with self.assertRaisesRegex(TypeError, "contract_size"):
            compat.Backtest(market_data(), compat.Strategy, contract_size=100_000)

    def test_returned_order_and_open_position_types(self):
        class OneTrade(compat.Strategy):
            def next(self):
                if len(self.data) == 2:
                    self.order = self.buy(size=2)
                if len(self.data) == 3:
                    self.trade = self.trades[0]
                    self.position.close()

        run = compat.Backtest(market_data(), OneTrade).run()
        strategy = run["_strategy"]
        self.assertIsInstance(strategy.order, compat.Order)
        self.assertIsInstance(strategy.position, compat.Position)
        self.assertIsInstance(strategy.trade, compat.Trade)
        self.assertEqual(run["# Trades"], 1)

    def test_invalid_bracket_is_rejected(self):
        class Invalid(compat.Strategy):
            def next(self):
                self.buy(size=1, limit=9, sl=10)

        with self.assertRaisesRegex(ValueError, "SL and TP"):
            compat.Backtest(market_data(), Invalid).run()
