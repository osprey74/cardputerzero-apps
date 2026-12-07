"""Chain Encoder の割り当て（SdrApp.on_encoder）の確認。受信機は呼ばれた操作を記録する偽物。"""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
import sdr_receiver  # noqa: E402


class FakeRx:
    def __init__(self):
        self.calls = []

    def __getattr__(self, name):
        return lambda *a: self.calls.append((name, *a))


def inp(**kw):
    return {"red_rot": 0, "blue_rot": 0, "red_press": 0, "blue_press": 0, **kw}


class EncoderTest(unittest.TestCase):
    def setUp(self):
        self.rx = FakeRx()
        self.app = sdr_receiver.SdrApp.__new__(sdr_receiver.SdrApp)
        self.app.rx, self.app.view = self.rx, "RX"
        self.app.stations, self.app.cursor = sdr_receiver.stationlist.StationList([]), 0
        self.rx.band = ("FM", 80400, "WFM", 100, "fm", None)

    def test_rotation(self):
        self.assertTrue(self.app.on_encoder(inp(red_rot=-3, blue_rot=1)))
        self.assertEqual(self.rx.calls, [("tune", -3), ("set_band", 1)])

    def test_blue_press_depends_on_view(self):
        self.app.on_encoder(inp(blue_press=1))
        self.app.view = "SCOPE"
        self.app.on_encoder(inp(blue_press=1))
        self.assertEqual(self.rx.calls, [("toggle",), ("toggle_span",)])

    def test_red_press_switches_view(self):
        self.app.on_encoder(inp(red_press=1))
        self.assertEqual(self.app.view, "SCOPE")
        self.app.on_encoder(inp(red_press=1))
        self.assertEqual(self.app.view, "LIST")       # LIST での赤の押下は局の決定（test_stationlist）

    def test_no_input(self):
        self.assertFalse(self.app.on_encoder(inp()))
        self.assertEqual(self.rx.calls, [])


if __name__ == "__main__":
    unittest.main()
