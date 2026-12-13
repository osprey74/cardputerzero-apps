"""計算部分（meter.py）の確認。画面も受信経路も使わない。"""
import csv
import os
import sys
import tempfile
import unittest

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(_HERE, "..", "src"))
sys.path.insert(0, os.path.join(_HERE, "..", "..", "..", "shared"))
import meter  # noqa: E402
from meter import Sample  # noqa: E402


class FormatTest(unittest.TestCase):
    def test_volt(self):
        self.assertEqual(meter.fmt_volt(5.0184), ("5.018", "V"))
        self.assertEqual(meter.fmt_volt(None), ("—", "V"))

    def test_amp_switches_unit(self):
        self.assertEqual(meter.fmt_amp(0.2346), ("234.6", "mA"))
        self.assertEqual(meter.fmt_amp(-0.0051), ("-5.1", "mA"))
        self.assertEqual(meter.fmt_amp(1.5), ("1.500", "A"))
        self.assertEqual(meter.fmt_amp(0.99996), ("1.000", "A"))     # 1000.0mA とは書かない
        self.assertEqual(meter.fmt_amp(0.9994), ("999.4", "mA"))

    def test_watt_switches_unit(self):
        self.assertEqual(meter.fmt_watt(0.0184), ("18.4", "mW"))
        self.assertEqual(meter.fmt_watt(1.177), ("1.177", "W"))

    def test_joined(self):
        self.assertEqual(meter.joined(meter.fmt_amp(0.012)), "12.0mA")
        self.assertEqual(meter.joined(meter.fmt_amp(None)), "—")


class JudgeTest(unittest.TestCase):
    def test_within_5_percent(self):
        self.assertEqual(meter.judge_voltage(5.0, 5.0)[0], "ok")
        self.assertEqual(meter.judge_voltage(4.75, 5.0)[0], "ok")
        self.assertEqual(meter.judge_voltage(5.25, 5.0)[0], "ok")
        self.assertEqual(meter.judge_voltage(3.2, 3.3)[0], "ok")

    def test_outside(self):
        lv, dev = meter.judge_voltage(4.7, 5.0)
        self.assertEqual(lv, "low")
        self.assertAlmostEqual(dev, -6.0)
        self.assertEqual(meter.judge_voltage(5.3, 5.0)[0], "high")
        self.assertEqual(meter.judge_voltage(5.0, 12.0)[0], "low")

    def test_no_input(self):
        self.assertEqual(meter.judge_voltage(0.01, 5.0), ("open", None))
        self.assertEqual(meter.judge_voltage(None, 5.0), ("none", None))

    def test_continuity(self):
        self.assertEqual(meter.continuity(0.0051, 1.0), "ok")
        self.assertEqual(meter.continuity(-0.0051, 1.0), "ok")       # 逆向きでも流れていれば導通
        self.assertEqual(meter.continuity(0.0003, 1.0), "ng")
        self.assertEqual(meter.continuity(0.0, 1.0), "ng")
        self.assertEqual(meter.continuity(None, 1.0), "none")

    def test_clamp_threshold(self):
        self.assertEqual(meter.clamp_threshold(0.0), 0.5)
        self.assertEqual(meter.clamp_threshold(99), 20.0)
        self.assertEqual(meter.clamp_threshold(1.26), 1.5)


class StatsHistoryTest(unittest.TestCase):
    def test_stats(self):
        st = meter.Stats()
        self.assertIsNone(st.avg)
        for x in (1.0, 3.0, 2.0):
            st.add(x)
        self.assertEqual((st.min, st.max, st.avg), (1.0, 3.0, 2.0))
        st.reset()
        self.assertEqual((st.n, st.min, st.max), (0, None, None))

    def test_history_window(self):
        h = meter.History()
        for t in range(100):
            h.add(Sample(float(t), 5.0, 0.1, 0.5))
        w = h.window(30, now=99.0)
        self.assertEqual(w[0][0], 69.0)
        self.assertEqual(len(w), 31)

    def test_axis_range(self):
        lo, hi = meter.axis_range([5.0, 5.0], 0.1)
        self.assertLess(lo, 4.96)
        self.assertGreater(hi, 5.04)
        lo, hi = meter.axis_range([0.0, 10.0], 0.1)
        self.assertEqual((lo, hi), (-1.0, 11.0))
        self.assertEqual(meter.axis_range([], 2.0), (0.0, 2.0))


class CsvLogTest(unittest.TestCase):
    def test_write_and_name(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = meter.CsvLog(os.path.join(tmp, "logs"))
            self.assertFalse(log.active)
            now = 1_800_000_000.0
            p1 = log.start(now)
            log.write(Sample(now, 5.018, 0.2346, 1.1772))
            log.write(Sample(now + 0.2, 5.017, -0.0051, -0.0256))
            self.assertEqual(log.stop(), p1)
            self.assertEqual(log.rows, 2)
            self.assertIsNone(log.stop())
            p2 = log.start(now)                       # 同じ分にもう 1 回
            log.stop()
            self.assertNotEqual(p1, p2)
            self.assertTrue(p2.endswith("_2.csv"))
            with open(p1, newline="", encoding="utf-8") as f:
                rows = list(csv.reader(f))
            self.assertEqual(rows[0], meter.CsvLog.HEADER)
            self.assertEqual(rows[1][1:], ["1800000000000", "5.018", "0.2346", "1.1772"])
            self.assertEqual(rows[2][2:], ["5.017", "-0.0051", "-0.0256"])

    def test_write_without_start_is_ignored(self):
        log = meter.CsvLog("unused")
        log.write(Sample(0.0, 1.0, 1.0, 1.0))
        self.assertEqual(log.rows, 0)


class ZeroLedTest(unittest.TestCase):
    def test_zero_from(self):
        z, why = meter.zero_from([0.001, 0.0012, 0.0008, 0.001, 0.001])
        self.assertAlmostEqual(z, 0.001)
        self.assertEqual(why, "")
        self.assertIsNone(meter.zero_from([0.001])[0])               # 点が足りない
        z, why = meter.zero_from([0.2] * 10)
        self.assertIsNone(z)
        self.assertIn("負荷", why)

    def test_led_priority(self):
        kw = dict(live=True, rewire=False, ng=False, armed=False, logging=False)
        self.assertEqual(meter.led_color(**kw), meter.LED["measure"])
        self.assertEqual(meter.led_color(**{**kw, "logging": True}), meter.LED["log"])
        self.assertEqual(meter.led_color(**{**kw, "logging": True, "armed": True}), meter.LED["armed"])
        self.assertEqual(meter.led_color(**{**kw, "logging": True, "ng": True}), meter.LED["ng"])
        self.assertEqual(meter.led_color(**{**kw, "ng": True, "rewire": True}), meter.LED["rewire"])
        self.assertEqual(meter.led_color(**{**kw, "live": False, "ng": True}), meter.LED["off"])


class DemoSourceTest(unittest.TestCase):
    def test_commands(self):
        from cores3_bridge import CaptureAssembler
        src = meter.DemoSource()
        src.send("avg 64")
        self.assertEqual(src.avg, 64)
        src.send("cap arm 100")
        src._finish_capture()
        asm = CaptureAssembler()
        caps = [c for c in (asm.feed(lg) for lg in src.drain_logs()) if c]
        self.assertEqual(len(caps), 1)
        self.assertTrue(caps[0].complete)
        self.assertAlmostEqual(caps[0].thr, 0.1)
        self.assertAlmostEqual(caps[0].peak, 2.4, places=2)


if __name__ == "__main__":
    unittest.main()
