"""mlx90614 のデモ供給元のテスト（CoreS3 不要）。

実行: python -m unittest discover -s shared/mlx90614/tests
"""
from __future__ import annotations

import os
import sys
import time
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))

from mlx90614 import DemoSource  # noqa: E402

class TestDemo(unittest.TestCase):
    def test_curve(self):
        self.assertAlmostEqual(DemoSource.curve(0), 24.0)
        self.assertGreater(DemoSource.curve(39), 100)
        self.assertLess(DemoSource.curve(59), 40)

    def test_runs(self):
        src = DemoSource(interval=0.02).start()
        time.sleep(0.2)
        got = src.drain()
        src.close()
        self.assertTrue(got)
        self.assertEqual(src.status()["state"], "ok")
        ts, obj, amb = got[0]
        self.assertAlmostEqual(obj, 24.0, delta=2)


if __name__ == "__main__":
    unittest.main()
