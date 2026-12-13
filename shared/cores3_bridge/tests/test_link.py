"""受信口（link.py）の確認。USB も BLE も使わず、経路の選び方と行の組み立てだけを見る。"""
import os
import sys
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
from cores3_bridge import Frame, parse_line  # noqa: E402
from cores3_bridge import link as linkmod  # noqa: E402
from cores3_bridge.link import CoreS3Link, LineAssembler, choose_transport  # noqa: E402

LINE = ('{"seq":12,"ble":{"conn":1,"mtu":255,"fail":0},"bat":{"pct":87,"chg":0,"v":3.95},'
        '"ina":{"v":5.018,"i":0.2346,"p":1.1760},"ncir":{"t_obj":nan,"t_amb":nan},"enc":[]}')


class ChooseTest(unittest.TestCase):
    def test_auto_prefers_usb(self):
        self.assertEqual(choose_transport("auto", "/dev/ttyACM0"), "usb")
        self.assertEqual(choose_transport("auto", None), "ble")

    def test_auto_without_modules(self):
        self.assertEqual(choose_transport("auto", "/dev/ttyACM0", have_serial=False), "ble")
        self.assertIsNone(choose_transport("auto", None, have_bleak=False))
        self.assertEqual(choose_transport("auto", "/dev/ttyACM0", have_bleak=False), "usb")

    def test_fixed(self):
        self.assertEqual(choose_transport("ble", "/dev/ttyACM0"), "ble")
        self.assertIsNone(choose_transport("usb", None))
        self.assertEqual(choose_transport("usb", "COM3"), "usb")
        self.assertIsNone(choose_transport("ble", None, have_bleak=False))


class LineAssemblerTest(unittest.TestCase):
    def test_chunks_become_lines(self):
        asm = LineAssembler()
        data = (LINE + "\n" + LINE + "\n").encode()
        lines = []
        for k in range(0, len(data), 20):             # MTU 23 のときの 20 バイトずつ
            lines += asm.feed(data[k:k + 20])
        self.assertEqual(lines, [LINE, LINE])
        fr = parse_line(lines[0])
        self.assertIsInstance(fr, Frame)
        self.assertEqual((fr.ina.v, fr.ina.i), (5.018, 0.2346))
        self.assertIsNone(fr.ncir.t_obj)

    def test_partial_line_waits(self):
        asm = LineAssembler()
        self.assertEqual(asm.feed(b'{"a":'), [])
        self.assertEqual(asm.feed(b'1}\r\n{"b"'), ['{"a":1}'])
        asm.reset()                                   # つなぎ直したら前の切れ端は捨てる
        self.assertEqual(asm.feed(b':2}\n'), [":2}"])

    def test_overflow_is_dropped(self):
        asm = LineAssembler(limit=16)
        self.assertEqual(asm.feed(b"x" * 40), [])
        self.assertEqual(asm.feed(b"ok\n"), ["ok"])


class LinkTest(unittest.TestCase):
    def test_bad_mode(self):
        with self.assertRaises(ValueError):
            CoreS3Link(mode="wifi")

    def test_ble_mode_ignores_usb(self):
        self.assertIsNone(CoreS3Link(mode="ble", port="/dev/ttyACM0")._usb_port())
        self.assertEqual(CoreS3Link(mode="usb", port="COM3")._usb_port(), "COM3")

    def test_push_and_drain(self):
        ln = CoreS3Link()
        self.assertEqual(ln.status()["state"], "off")
        ln._push(parse_line(LINE))
        st = ln.status()
        self.assertEqual((st["state"], st["frames"]), ("ok", 1))
        got = ln.drain()
        self.assertEqual(len(got), 1)
        self.assertAlmostEqual(got[0][0], time.time(), delta=2)
        self.assertEqual(ln.drain(), [])

    def test_no_modules_stops_with_reason(self):
        orig = linkmod.have_module
        linkmod.have_module = lambda name: False
        try:
            ln = CoreS3Link().start()
            ln._thread.join(timeout=2)
            st = ln.status()
            self.assertEqual(st["state"], "nodata")
            self.assertIn("python3-bleak", st["error"])
            ln.close()
        finally:
            linkmod.have_module = orig

    def test_waits_when_nothing_to_connect(self):
        orig = linkmod.have_module
        linkmod.have_module = lambda name: name == "serial"      # BLE なし・USB も見当たらない
        try:
            ln = CoreS3Link(mode="usb", retry=0.05)
            ln._usb_port = lambda: None
            ln.start()
            time.sleep(0.2)
            st = ln.status()
            self.assertEqual((st["state"], st["transport"]), ("wait", None))
            ln.close()
            self.assertIsNone(ln._thread)
        finally:
            linkmod.have_module = orig


if __name__ == "__main__":
    unittest.main()
