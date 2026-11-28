"""App15 の判定・統計・推移・測定点・CSV のテスト（画面・センサー不要）。

実行: python -m unittest discover -s apps/ncir_thermometer/tests
"""
from __future__ import annotations

import csv
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src")))

from thermo import (Checkpoints, CsvLog, Preset, Smoother, Stats, Trend, c_to_f, classify,  # noqa: E402
                    fmt_temp, presets_from_config, ratio)


class TestClassify(unittest.TestCase):
    def test_limit(self):
        p = Preset("CPU", "業務", "limit", warn=80, alert=90)
        self.assertEqual(classify(p, 79.9), "normal")
        self.assertEqual(classify(p, 80.0), "warn")
        self.assertEqual(classify(p, 90.0), "alert")
        self.assertEqual(classify(p, None), "none")

    def test_target(self):
        p = Preset("揚げ油", "料理", "target", target=180, tol=10)
        self.assertEqual(classify(p, 169.9), "low")
        self.assertEqual(classify(p, 170.0), "ok")
        self.assertEqual(classify(p, 190.0), "ok")
        self.assertEqual(classify(p, 190.1), "high")

    def test_ratio(self):
        p = Preset("x", "汎用", "limit", warn=80, alert=100)
        self.assertEqual(ratio(p, 100), 1.0)
        self.assertEqual(ratio(p, 500), 1.0)
        self.assertEqual(ratio(p, -50), 0.0)
        t = Preset("y", "料理", "target", target=100, tol=5)
        self.assertAlmostEqual(ratio(t, 100), 0.5)

    def test_custom_from_config(self):
        ps = presets_from_config({"custom": {"warn": 40, "alert": 45}})
        c = next(p for p in ps if p.group == "カスタム")
        self.assertEqual((c.warn, c.alert), (40, 45))
        ps = presets_from_config({"custom": {"warn": 50, "alert": 45}})   # 逆転は無視
        c = next(p for p in ps if p.group == "カスタム")
        self.assertLess(c.warn, c.alert)

    def test_units(self):
        self.assertEqual(c_to_f(100), 212)
        self.assertEqual(fmt_temp(36.54, "C"), "36.5")
        self.assertEqual(fmt_temp(0, "F"), "32.0")
        self.assertEqual(fmt_temp(None), "—")
        p = Preset("湯", "料理", "target", target=100, tol=5)
        self.assertEqual(p.summary("F"), "目標 212±9℉")


class TestStats(unittest.TestCase):
    def test_smoother(self):
        s = Smoother(4)
        for v in (10, 20, 30, 40, 50):
            s.add(v)
        self.assertEqual(s.value(), 35)
        self.assertEqual(s.cycle(), 8)
        self.assertEqual(s.value(), 30)
        self.assertEqual(Smoother(3).n, 4)         # 不正な窓は既定に

    def test_stats(self):
        st = Stats()
        self.assertIsNone(st.avg)
        for v in (30, None, 10, 20):
            st.add(v)
        self.assertEqual((st.min, st.max, st.avg, st.n), (10, 30, 20, 3))
        st.reset()
        self.assertIsNone(st.max)

    def test_trend(self):
        tr = Trend()
        self.assertIsNone(tr.add(100.1, 10))
        self.assertIsNone(tr.add(100.6, 20))
        self.assertEqual(tr.add(101.2, 40), (100, 15))
        self.assertEqual(tr.window(30, 101.5), [(100, 15)])
        self.assertEqual(tr.window(30, 200), [])

    def test_checkpoints(self):
        cp = Checkpoints()
        for i in range(8):
            _, dropped = cp.add(i, 20 + i, None)
            self.assertFalse(dropped)
        p, dropped = cp.add(9, 99, 25)
        self.assertTrue(dropped)
        self.assertEqual(len(cp.items), 8)
        self.assertEqual(cp.items[0].no, 2)
        self.assertEqual(p.no, 9)
        self.assertEqual(cp.remove_last().no, 9)


class TestCsv(unittest.TestCase):
    def test_write(self):
        with tempfile.TemporaryDirectory() as d:
            log = CsvLog(os.path.join(d, "logs"))
            p1 = log.start(1795828379.0)
            log.write(1795828379.0, 36.5, None, "汎用", "normal")
            log.write(1795828380.0, 101.25, 23.5, "汎用", "alert")
            self.assertEqual(log.stop(), p1)
            p2 = log.start(1795828379.0)             # 同じ分にもう一度
            log.stop()
            self.assertNotEqual(p1, p2)
            with open(p1, encoding="utf-8") as f:
                rows = list(csv.reader(f))
            self.assertEqual(rows[0], CsvLog.HEADER)
            self.assertEqual(rows[1][1:], ["1795828379000", "36.50", "", "汎用", "normal"])
            self.assertEqual(rows[2][2:4], ["101.25", "23.50"])


if __name__ == "__main__":
    unittest.main()
