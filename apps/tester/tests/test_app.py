"""TesterApp の操作（キー・ノブ）と描画の確認。受信口は決まったフレームを返す偽物。"""
import os
import sys
import tempfile
import time
import unittest

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(_HERE, "..", "src"))
sys.path.insert(0, os.path.join(_HERE, "..", "..", "..", "shared"))
import tester  # noqa: E402
from cores3_bridge import Battery, Encoder, Frame, Power  # noqa: E402
from fb_ui import KEY  # noqa: E402


class FakeLink:
    def __init__(self, transport="ble", state="ok"):
        self.q = []
        self.st = {"state": state, "transport": transport, "detail": "", "error": None, "frames": 0}
        self.closed = False

    def push(self, v, i, enc=(), ts=None):
        ina = None if v is None else Power(v=v, i=i, p=None)
        self.q.append((time.time() if ts is None else ts,
                       Frame(bat=Battery(pct=80, chg=0, v=3.9), ina=ina, encoders=list(enc))))

    def drain(self):
        out, self.q = self.q, []
        return out

    def status(self):
        return dict(self.st)

    def close(self):
        self.closed = True


def enc(role, cnt, pc):
    return Encoder(id=1, role=role, uid="", cnt=cnt, delta=0, btn=0, pc=pc)


def inp(**kw):
    return {"red_rot": 0, "blue_rot": 0, "red_press": 0, "blue_press": 0, **kw}


class AppTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.link = FakeLink()
        self.app = tester.TesterApp({}, self.link, os.path.join(self.tmp.name, "logs"), persist=False)

    def tearDown(self):
        self.app.close()
        self.tmp.cleanup()

    def key(self, name):
        return self.app.on_key(KEY[name], False)

    # ---- 測定値 ----
    def test_ingest_computes_power(self):
        self.link.push(5.0, 0.2)
        self.assertTrue(self.app.tick())
        self.assertAlmostEqual(self.app.cur.p, 1.0)
        self.assertEqual(self.app.st["i"].max, 0.2)
        self.assertTrue(self.app.fresh())

    def test_missing_ina(self):
        self.link.push(None, None)
        self.app.tick()
        self.assertIsNone(self.app.cur)
        self.assertTrue(self.app.ina_missing)
        self.app.render()                             # 案内の画面が描ける

    def test_stale_value(self):
        self.link.push(5.0, 0.2, ts=time.time() - 10)
        self.app.tick()
        self.assertFalse(self.app.fresh())

    # ---- 画面 ----
    def test_view_keys(self):
        self.key("tab")
        self.assertEqual(self.app.view, "VOLT")
        self.key("left")
        self.assertEqual(self.app.view, "METER")
        self.key("left")
        self.assertEqual(self.app.view, "CONT")
        self.key("3")
        self.assertEqual(self.app.view, "GRAPH")
        self.key("esc")
        self.assertEqual(self.app.view, "METER")

    def test_wiring_notice(self):
        self.assertIn("結線1", self.app.msg)
        self.key("2")
        self.assertTrue(self.app.msg.startswith("結線を変更"))
        self.assertIn("結線2", self.app.msg)
        self.key("3")                                 # グラフは結線を問わない
        self.key("2")
        self.assertFalse(self.app.msg.startswith("結線を変更"))

    def test_voltage_preset(self):
        self.key("2")
        self.assertEqual(tester.V_PRESETS[self.app.vi], 5.0)
        self.key("up")
        self.assertEqual(tester.V_PRESETS[self.app.vi], 12.0)
        self.key("up")
        self.assertEqual(tester.V_PRESETS[self.app.vi], 3.3)

    def test_hold(self):
        self.link.push(5.0, 0.2)
        self.app.tick()
        self.key("enter")
        self.link.push(3.3, 0.1)
        self.app.tick()
        self.assertEqual(self.app.shown().v, 5.0)
        self.key("enter")
        self.assertEqual(self.app.shown().v, 3.3)

    def test_reset(self):
        self.link.push(5.0, 0.2)
        self.app.tick()
        self.key("r")
        self.assertIsNone(self.app.st["v"].max)

    # ---- 導通 ----
    def test_continuity_needs_confirm_every_time(self):
        self.key("4")
        self.assertTrue(self.app.need_confirm())
        self.key("up")                                # 確認前はしきい値を変えない
        self.assertEqual(self.app.cont_ma, tester.CONT_DEFAULT_MA)
        self.key("enter")
        self.assertFalse(self.app.need_confirm())
        self.key("up")
        self.assertEqual(self.app.cont_ma, tester.CONT_DEFAULT_MA + 0.5)
        self.key("1")
        self.key("4")
        self.assertTrue(self.app.need_confirm())

    def test_enter_in_continuity_does_not_hold(self):
        self.link.push(0.01, 0.005)
        self.app.tick()
        self.key("4")
        self.key("enter")
        self.key("enter")
        self.assertIsNone(self.app.hold)

    # ---- 記録 ----
    def test_log(self):
        self.key("l")
        self.assertTrue(self.app.log.active)
        self.link.push(5.0, 0.2)
        self.link.push(5.0, 0.3)
        self.app.tick()
        path = self.app.log.path
        self.key("l")
        self.assertFalse(self.app.log.active)
        with open(path, encoding="utf-8") as f:
            self.assertEqual(len(f.readlines()), 3)

    # ---- ノブ ----
    def test_encoder_mapping(self):
        self.app.on_encoder(inp(red_rot=1))
        self.assertEqual(self.app.view, "VOLT")
        self.app.on_encoder(inp(blue_rot=-1))
        self.assertEqual(tester.V_PRESETS[self.app.vi], 3.3)
        self.app.on_encoder(inp(blue_press=1))
        self.assertTrue(self.app.log.active)
        self.app.on_encoder(inp(blue_press=1))
        self.assertFalse(self.app.log.active)
        self.app.on_encoder(inp(red_rot=2))
        self.assertTrue(self.app.need_confirm())
        self.app.on_encoder(inp(red_press=1))         # 導通の確認
        self.assertFalse(self.app.need_confirm())
        self.app.st["v"].add(1.0)
        self.app.on_encoder(inp(red_press=1))         # それ以外ではリセット
        self.assertIsNone(self.app.st["v"].max)

    def test_encoder_from_frames(self):
        self.link.push(5.0, 0.0, enc=[enc("R", 10, 0), enc("B", 0, 0)])
        self.app.tick()                               # 最初のフレームは基準になるだけ
        self.assertEqual(self.app.view, "METER")
        self.link.push(5.0, 0.0, enc=[enc("R", 11, 0), enc("B", 0, 1)])
        self.app.tick()
        self.assertEqual(self.app.view, "VOLT")
        self.assertTrue(self.app.log.active)

    # ---- 描画 ----
    def test_render_all_views(self):
        self.app.render()                             # 測定値なし（待ち）
        for v, i in ((5.0, 0.2346), (0.0, 0.0), (12.4, 2.5), (4.9, -0.0123)):
            self.link.push(v, i)
            self.app.tick()
            for view in tester.VIEWS:
                self.app.goto(view)
                img = self.app.render()               # 導通は確認の画面
                self.assertEqual(img.size, (320, 170))
                if view == "CONT":
                    self.app.confirm()
                    self.app.render()
        self.app.goto("METER")
        self.app.toggle_hold()
        self.app.toggle_log()
        self.app.render()

    def test_close_closes_link(self):
        self.app.close()
        self.assertTrue(self.link.closed)


if __name__ == "__main__":
    unittest.main()
