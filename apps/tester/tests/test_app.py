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
        self.logs = []
        self.sent = []
        self.fw = "0.10.0"
        self.unit, self.avg = "10A", 16
        self.cap_state, self.cap_id = 0, 0
        self.st = {"state": state, "transport": transport, "detail": "", "error": None, "frames": 0}
        self.closed = False

    def push(self, v, i, enc=(), ts=None):
        ina = None if v is None else Power(v=v, i=i, p=None, unit=self.unit, avg=self.avg)
        if v is None and self.cap_state in (1, 2):
            ina = Power(v=None, i=None, p=None, unit=self.unit, avg=self.avg)
        self.q.append((time.time() if ts is None else ts,
                       Frame(bat=Battery(pct=80, chg=0, v=3.9), ina=ina, encoders=list(enc), fw=self.fw,
                             cap_state=self.cap_state if self.fw else None,
                             cap_id=self.cap_id if self.fw else None)))

    def send(self, cmd):
        self.sent.append(cmd)
        return True

    def drain_logs(self):
        out, self.logs = self.logs, []
        return out

    def capture(self, raw, missing_first=False, thr=0.05):
        """記録の結果の行を積む。missing_first なら最初のデータ行を落とす。"""
        self.cap_id += 1
        self.cap_state = 3
        head = {"log": "cap", "ev": "head", "id": self.cap_id, "unit": self.unit, "lsb": 0.001,
                "dt_us": 500, "gap_us": 800, "pre": 2, "n": len(raw), "thr": thr}
        data = [{"log": "cap", "ev": "data", "id": self.cap_id, "off": k, "d": raw[k:k + 4]}
                for k in range(0, len(raw), 4)]
        self.logs += [head] + (data[1:] if missing_first else data)
        self.logs.append({"log": "cap", "ev": "end", "id": self.cap_id, "n": len(raw)})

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
        self.assertEqual(self.app.view, "INRUSH")
        self.key("4")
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

    # ---- CoreS3 への指示（FW 0.10.0〜） ----
    def test_avg_cycles_from_reported_value(self):
        self.link.push(5.0, 0.2)
        self.app.tick()
        self.key("a")
        self.assertEqual(self.link.sent[-1], "avg 64")
        self.link.avg = 128
        self.link.push(5.0, 0.2)
        self.app.tick()
        self.key("a")
        self.assertEqual(self.link.sent[-1], "avg 1")

    def test_old_firmware_sends_nothing(self):
        self.link.fw = None
        self.link.push(5.0, 0.2)
        self.app.tick()
        self.key("a")
        self.key("5")
        self.key("enter")
        self.assertEqual(self.link.sent, [])
        self.assertIn("0.10.0", self.app.msg)
        self.app.render()

    def test_zero_offset(self):
        for _ in range(6):
            self.link.push(5.0, 0.0012)
        self.app.tick()
        self.key("0")
        self.assertAlmostEqual(self.app.zero["10A"], 0.0012)
        self.link.push(5.0, 0.2012)
        self.app.tick()
        self.assertAlmostEqual(self.app.cur.i, 0.2)
        self.assertAlmostEqual(self.app.cur.p, 1.0)
        self.key("backspace")
        self.assertEqual(self.app.zero, {})

    def test_zero_refused_under_load(self):
        for _ in range(6):
            self.link.push(5.0, 0.2)
        self.app.tick()
        self.key("0")
        self.assertEqual(self.app.zero, {})
        self.assertIn("負荷", self.app.msg)

    def test_beep_on_continuity(self):
        self.link.push(0.0, 0.0)
        self.app.tick()
        self.key("4")
        self.key("enter")
        self.link.push(0.0, 0.0)
        self.link.push(0.01, 0.005)
        self.link.push(0.01, 0.005)                   # OK が続いても鳴らすのは 1 回
        self.app.tick()
        self.assertEqual([c for c in self.link.sent if c.startswith("beep")], ["beep 2400 120"])
        self.link.push(0.0, 0.0)
        self.link.push(0.01, 0.005)
        self.app.tick()
        self.assertEqual(len([c for c in self.link.sent if c.startswith("beep")]), 2)
        self.key("b")                                 # 音を切る
        self.link.push(0.0, 0.0)
        self.link.push(0.01, 0.005)
        self.app.tick()
        self.assertEqual(len([c for c in self.link.sent if c.startswith("beep")]), 2)

    def test_led_follows_state(self):
        self.link.push(5.0, 0.2, enc=[enc("R", 0, 0)])
        self.app.icon_until = 0
        self.app.tick()
        self.assertEqual(self.link.sent[-1], "led * 003000")          # 測定中＝緑
        n = len(self.link.sent)
        self.link.push(5.0, 0.2, enc=[enc("R", 0, 0)])
        self.app.tick()
        self.assertEqual(len(self.link.sent), n)                      # 変わらなければ送らない
        self.key("l")
        self.link.push(5.0, 0.2, enc=[enc("R", 0, 0)])
        self.app.tick()
        self.assertEqual(self.link.sent[-1], "led * 000040")          # 記録中＝青
        self.key("2")                                                 # 結線が変わる＝紫
        self.link.push(5.0, 0.2, enc=[enc("R", 0, 0)])
        self.app.ingest()
        self.app.update_led()
        self.assertEqual(self.link.sent[-1], "led * 300030")
        self.app.close()
        self.assertEqual(self.link.sent[-1], "led * 000000")

    def test_led_not_sent_without_encoder(self):
        self.link.push(5.0, 0.2)
        self.app.tick()
        self.assertEqual(self.link.sent, [])

    # ---- 突入電流 ----
    def test_inrush_arm_cancel_and_leave(self):
        self.link.push(5.0, 0.0)
        self.app.tick()
        self.key("5")
        self.key("up")
        self.key("enter")
        self.assertEqual(self.link.sent[-1], "cap arm 100")
        self.link.cap_state = 1
        self.link.push(None, None)
        self.app.tick()
        self.assertTrue(self.app.capturing())
        self.assertFalse(self.app.ina_missing)
        self.key("up")                                # 待機中はしきい値を変えない
        self.assertEqual(tester.CAP_THRESHOLDS_MA[self.app.cap_ti], 100)
        self.app.render()
        self.key("1")                                 # 画面を離れると待機をやめる
        self.assertEqual(self.link.sent[-1], "cap off")
        self.app.render()                             # 待機中の案内

    def test_inrush_capture_saved(self):
        self.link.push(5.0, 0.0)
        self.app.tick()
        self.key("5")
        self.link.capture([0, 1, 900, 2400, 1200, 600, 300, 240])
        self.link.push(5.0, 0.24)
        self.app.tick()
        c = self.app.cap
        self.assertTrue(c.complete)
        self.assertAlmostEqual(c.peak, 2.4)
        self.assertEqual(c.time_ms(2), 0.0)
        self.assertAlmostEqual(c.above_ms, 3.0)       # 6 点 × 0.5ms
        with open(self.app.cap_path, encoding="utf-8") as f:
            rows = f.read().splitlines()
        self.assertTrue(rows[0].startswith("# unit=10A"))
        self.assertEqual(rows[1], "t_ms,current_a")
        self.assertEqual(len(rows), 2 + 8)
        self.app.render()

    def test_inrush_missing_rows_ask_resend(self):
        self.link.push(5.0, 0.0)
        self.app.tick()
        self.key("5")
        raw = [0, 1, 900, 2400, 1200, 600, 300, 240]
        self.link.capture(raw, missing_first=True)
        self.app.tick()
        self.assertIsNone(self.app.cap)
        self.assertEqual(self.link.sent[-1], "cap send")
        self.link.cap_id -= 1
        self.link.capture(raw)
        self.app.tick()
        self.assertTrue(self.app.cap.complete)

    def test_inrush_result_requested_after_reconnect(self):
        self.link.cap_state, self.link.cap_id = 3, 7
        self.link.push(5.0, 0.0)
        self.app.tick()
        self.assertNotIn("cap send", self.link.sent)  # ほかの画面では頼まない
        self.key("5")
        self.app.tick()
        self.assertEqual(self.link.sent[-1], "cap send")

    def test_wiring_icon(self):
        self.assertGreater(self.app.icon_until, time.time())
        self.app.render()
        self.key("r")                                 # 何か押すと消える
        self.assertEqual(self.app.icon_until, 0.0)
        for view in ("VOLT", "CONT"):
            self.app.goto(view)
            if view == "CONT":
                self.app.confirm()
            self.assertGreater(self.app.icon_until, time.time())
            self.link.push(5.0, 0.0)
            self.app.ingest()
            self.app.render()


if __name__ == "__main__":
    unittest.main()
