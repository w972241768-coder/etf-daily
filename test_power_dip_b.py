import unittest

import numpy as np
import pandas as pd

import etf_backtest_long as engine


class PowerDipTest(unittest.TestCase):
    def test_strict_ma_and_warmup(self):
        data = pd.DataFrame({"561700": [1.] * 60 + [2., .5]})
        self.assertEqual(engine.power_allowed(data).tolist(), [False] * 60 + [True, False])

    def test_dip_only_and_fallback(self):
        rng = np.random.default_rng(20261214)
        codes = ["159967", "561700", "518880"]
        rets = pd.DataFrame(rng.normal(size=(60, 3)), columns=codes)
        mom = rets.copy()
        mom.iloc[-1] = [-.1, .3, .2]
        vol = mom.copy()
        ok = pd.Series(False, index=mom.index)

        def choose():
            return engine.dip_b_choice(59, codes[0], mom, vol, rets, ok)

        vol.iloc[-1, 0] = .35
        self.assertEqual(choose(), codes[0])
        vol.iloc[-1, 0] = .36
        self.assertEqual(choose(), codes[2])
        ok.iloc[-1] = True
        self.assertEqual(choose(), codes[1])
        mom.iloc[-1, 0] = 0
        self.assertEqual(choose(), codes[0])
        mom.iloc[-1, 0] = -.1
        rets.iloc[:11] = np.nan
        self.assertEqual(choose(), codes[0])


if __name__ == "__main__":
    unittest.main()
