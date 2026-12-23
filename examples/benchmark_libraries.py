"""Compare backtestingfx with other Python backtesting libraries on one workload.

A long-only SMA crossover holds 1,000 units, fills at the next bar's open, pays no costs,
and starts with $10,000. Every library must reach the same final equity before its time
counts. Each timing covers indicators, simulation, and reading the final equity:

    python -m pip install backtesting==0.6.6 backtrader vectorbt matplotlib
    python examples/benchmark_libraries.py docs/images
"""

from importlib.metadata import version
from pathlib import Path
from statistics import median
import itertools
import multiprocessing
import os
import sys
import time
import warnings

import numpy as np
import pandas as pd

from compare_bt import load_data

CASH = 10_000
UNITS = 1000
FAST, SLOW = 10, 50
GRID = {"fast": list(range(5, 29)), "slow": list(range(40, 100, 5))}
COMBINATIONS = list(itertools.product(*GRID.values()))


def wants_long(close, fast, slow):
    return (close.rolling(fast).mean() > close.rolling(slow).mean()).to_numpy()


def make_backtestingfx(data):
    from backtestingfx import Backtest, Strategy

    class Sma(Strategy):
        def init(self):
            self.long = wants_long(data["close"], FAST, SLOW)

        def next(self):
            if self.long[self.index]:
                if not self.has_positions:
                    self.buy(UNITS)
            elif self.has_positions:
                self.close_all()

    options = {"cash": CASH, "contract_size": 1, "trade_on_close": False, "finalize_trades": False}

    def signal(frame, fast, slow):
        return np.where(wants_long(frame["close"], fast, slow), float(UNITS), 0.0)

    def grid():
        results = Backtest(data, **options).optimize(signal, maximize="final_equity", **GRID)
        return {(p["fast"], p["slow"]): stats.final_equity for p, stats in results}

    return (lambda: Backtest(data, Sma, **options).run().final_equity), grid


def make_backtesting(data):
    from backtesting import Backtest, Strategy

    frame = data.rename(columns=str.capitalize)

    # Its worker processes pickle the strategy, so the class must be importable.
    global ReferenceSma

    class ReferenceSma(Strategy):
        fast, slow = FAST, SLOW

        def init(self):
            self.long = wants_long(self.data.Close.s, self.fast, self.slow)

        def next(self):
            if self.long[len(self.data) - 1]:
                if not self.position:
                    self.buy(size=UNITS)
            elif self.position:
                self.position.close()

    ReferenceSma.__qualname__ = "ReferenceSma"

    def grid():
        _, heatmap = Backtest(frame, ReferenceSma, cash=CASH).optimize(
            maximize="Equity Final [$]", return_heatmap=True, **GRID)
        return heatmap.to_dict()

    return (lambda: Backtest(frame, ReferenceSma, cash=CASH).run()["Equity Final [$]"]), grid


def make_backtrader(data):
    import backtrader as bt

    naive = data.tz_localize(None)

    class Sma(bt.Strategy):
        params = (("fast", FAST), ("slow", SLOW))

        def __init__(self):
            self.long = wants_long(data["close"], self.p.fast, self.p.slow)

        def next(self):
            if self.long[len(self) - 1]:
                if not self.position:
                    self.buy(size=UNITS)
            elif self.position:
                self.close()

    def run(fast=FAST, slow=SLOW):
        cerebro = bt.Cerebro(stdstats=False)
        cerebro.adddata(bt.feeds.PandasData(dataname=naive))
        cerebro.addstrategy(Sma, fast=fast, slow=slow)
        cerebro.broker.setcash(CASH)
        cerebro.run()
        return cerebro.broker.getvalue()

    def grid():
        # Fork one worker per CPU, as backtesting.py does.
        global _run
        _run = run
        with multiprocessing.get_context("fork").Pool(os.cpu_count()) as pool:
            return dict(zip(COMBINATIONS, pool.starmap(_call_run, COMBINATIONS)))

    return run, grid


def _call_run(fast, slow):
    return _run(fast, slow)


def make_vectorbt(data):
    import vectorbt as vbt

    def run(combinations):
        signals = np.column_stack([wants_long(data["close"], *pair) for pair in combinations])
        # Shift by one bar so a decision fills at the next open.
        signals = np.vstack([np.zeros((1, len(combinations)), bool), signals[:-1]])
        portfolio = vbt.Portfolio.from_signals(
            data["close"], signals, ~signals, price=data["open"].to_numpy()[:, None],
            size=UNITS, init_cash=CASH, freq="1h")
        return np.atleast_1d(portfolio.final_value())

    return (lambda: run([(FAST, SLOW)])[0]), lambda: dict(zip(COMBINATIONS, run(COMBINATIONS)))


LIBRARIES = {"backtestingfx": make_backtestingfx, "backtesting": make_backtesting,
             "backtrader": make_backtrader, "vectorbt": make_vectorbt}


def measure(case, size, repeats):
    """Median milliseconds per library, rotating the order after one untimed warmup."""
    data = load_data(size)
    runs = {name: make(data)[case] for name, make in LIBRARIES.items()}
    samples = {name: [] for name in runs}
    names = list(runs)
    for repeat in range(repeats + 1):
        results = {}
        for name in names[repeat % len(names):] + names[:repeat % len(names)]:
            start = time.perf_counter()
            results[name] = runs[name]()
            if repeat:
                samples[name].append((time.perf_counter() - start) * 1000)
        expected = pd.Series(results["backtesting"], dtype=float)
        for name, result in results.items():
            actual = pd.Series(result, dtype=float).reindex(expected.index)
            np.testing.assert_allclose(actual, expected, rtol=0, atol=1e-6, err_msg=name)
    return {name: median(values) for name, values in samples.items()}


INK, MUTED, PANEL, LINES = "#e6edf3", "#8b949e", "#0d1117", "#21262d"
COLORS = {"backtestingfx": "#f7823b", "vectorbt": "#a78bfa", "backtesting": "#58a6ff", "backtrader": "#6e7f96"}
LABELS = {"backtesting": "backtesting.py"}


def duration(milliseconds):
    return f"{milliseconds / 1000:.1f} s" if milliseconds >= 1000 else f"{milliseconds:.0f} ms"


def style(axis, title):
    axis.set_facecolor(PANEL)
    axis.set_title(title, color=INK, loc="left", fontsize=14, fontweight="bold", pad=14)
    axis.tick_params(colors=MUTED, length=0, labelsize=11)
    axis.spines[:].set_visible(False)
    axis.set_axisbelow(True)


def draw_bars(axis, title, times):
    ordered = sorted(times, key=times.get, reverse=True)
    axis.barh([LABELS.get(name, name) for name in ordered], [times[name] for name in ordered],
              color=[COLORS[name] for name in ordered], height=.6)
    for row, name in enumerate(ordered):
        text = duration(times[name])
        if name != "backtestingfx":
            text += f"   {times[name] / times['backtestingfx']:.1f}× slower"
        axis.annotate(text, (times[name], row), (8, 0), textcoords="offset points", va="center",
                      color=COLORS[name] if name == "backtestingfx" else INK, fontsize=11,
                      fontweight="bold" if name == "backtestingfx" else "normal")
    axis.set_xlim(0, max(times.values()) * 1.42)
    axis.set_xticks([])
    style(axis, title)


def draw(output, single, grid, scaling):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    def save(figure, name):
        figure.savefig(output / name, dpi=160, facecolor=PANEL, bbox_inches="tight", pad_inches=.3)
        plt.close(figure)

    figure, axes = plt.subplots(1, 2, figsize=(13, 3.6), facecolor=PANEL)
    draw_bars(axes[0], "One backtest, 50,000 bars", single)
    draw_bars(axes[1], f"{len(COMBINATIONS)} parameter sets, 10,000 bars each", grid)
    figure.tight_layout(w_pad=3)
    save(figure, "speed.png")

    figure, axis = plt.subplots(figsize=(13, 4.6), facecolor=PANEL)
    for name in LIBRARIES:
        values = [times[name] for times in scaling.values()]
        axis.plot(list(scaling), values, color=COLORS[name], linewidth=2.8, marker="o", markersize=6)
        axis.annotate(LABELS.get(name, name), (list(scaling)[-1], values[-1]), (10, 0),
                      textcoords="offset points", color=COLORS[name], va="center",
                      fontsize=12, fontweight="bold")
    axis.set(xscale="log", yscale="log")
    axis.set_xticks(list(scaling), [f"{size:,}" for size in scaling])
    axis.minorticks_off()
    axis.yaxis.set_major_formatter(lambda value, _: duration(value))
    axis.set_xlabel("bars", color=MUTED)
    style(axis, "Time for one backtest by history length (log scale)")
    axis.grid(color=LINES, linewidth=.8)
    save(figure, "scaling.png")


def main():
    warnings.simplefilter("ignore")
    output = Path(sys.argv[1] if len(sys.argv) > 1 else "docs/images")
    output.mkdir(parents=True, exist_ok=True)
    print(", ".join(f"{name} {version(name)}" for name in LIBRARIES))
    scaling = {size: measure(0, size, repeats=5) for size in (2_000, 10_000, 50_000, 200_000)}
    grid = measure(1, 10_000, repeats=3)
    print("| Workload | " + " | ".join(LABELS.get(name, name) for name in LIBRARIES) + " |")
    print("| --- |" + " ---: |" * len(LIBRARIES))
    rows = {f"One backtest, {size:,} bars": times for size, times in scaling.items()}
    rows[f"{len(COMBINATIONS)}-run grid, 10,000 bars"] = grid
    for label, times in rows.items():
        print(f"| {label} | " + " | ".join(f"{times[name]:,.1f} ms" for name in LIBRARIES) + " |")
    draw(output, scaling[50_000], grid, scaling)


if __name__ == "__main__":
    main()
