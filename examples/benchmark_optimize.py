"""Time grid and SAMBO optimization against backtesting.py on the same strategy body.

Every timed pair must return the same heatmap. Requires backtesting==0.6.6, and the
`sambo` extra for the SAMBO case. Run against an installed release package.
"""

from statistics import median
import time
import warnings

import pandas as pd
from backtesting import Backtest as BtBacktest, Strategy as BtStrategy
from backtesting.lib import crossover
from backtestingfx import compat

from compare_bt import load_data

BARS = 10_000
CASES = {
    "grid, 48 runs": {"fast": list(range(5, 21, 2)), "slow": list(range(40, 100, 10))},
    "grid, 288 runs": {"fast": list(range(5, 29)), "slow": list(range(40, 100, 5))},
    "SAMBO, 60 tries": {"method": "sambo", "fast": [5, 30], "slow": [40, 120],
                        "max_tries": 60, "random_state": 1},
}


def sma(values, window):
    return pd.Series(values).rolling(window).mean()


class SmaCross:
    fast = 10
    slow = 50

    def init(self):
        self.fast_sma = self.I(sma, self.data.Close, self.fast)
        self.slow_sma = self.I(sma, self.data.Close, self.slow)

    def next(self):
        if crossover(self.fast_sma, self.slow_sma):
            self.buy(size=1000)
        elif crossover(self.slow_sma, self.fast_sma):
            self.position.close()


class ReferenceSmaCross(SmaCross, BtStrategy):
    pass


class CompatSmaCross(SmaCross, compat.Strategy):
    pass


def main(repeats=5):
    warnings.simplefilter("ignore")
    data = load_data(BARS).rename(columns=str.capitalize)
    apis = {"backtesting.py": BtBacktest(data, ReferenceSmaCross),
            "backtestingfx": compat.Backtest(data, CompatSmaCross)}
    for name, options in CASES.items():
        samples = {api: [] for api in apis}
        for repeat in range(repeats + 1):  # The first pair is an untimed warmup.
            heatmaps = {}
            for api in sorted(apis, reverse=bool(repeat % 2)):
                start = time.perf_counter()
                _, heatmaps[api] = apis[api].optimize(
                    maximize="Equity Final [$]", return_heatmap=True, **options)
                if repeat:
                    samples[api].append(time.perf_counter() - start)
            pd.testing.assert_series_equal(*heatmaps.values())
        expected, actual = (median(samples[api]) * 1000 for api in apis)
        print(f"{name}: backtesting.py {expected:.0f} ms, backtestingfx {actual:.0f} ms "
              f"({expected / actual:.2f}x)", flush=True)


if __name__ == "__main__":
    main()
