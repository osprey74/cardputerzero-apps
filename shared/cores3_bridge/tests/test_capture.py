"""突入電流の波形の組み立て（capture.py）と、FW 0.10.0 で増えた項目の読み取りの確認。"""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
from cores3_bridge import CaptureAssembler, CoreS3Link, LogLine, parse_line  # noqa: E402

HEAD = ('{"log":"cap","ev":"head","id":3,"unit":"10A","lsb":0.000320,"dt_us":500,"gap_us":900,'
        '"pre":2,"n":6,"thr":0.0500,"peak":0.9600}')
DATA1 = '{"log":"cap","ev":"data","id":3,"off":0,"d":[0,1,3000]}'
DATA2 = '{"log":"cap","ev":"data","id":3,"off":3,"d":[1500,-200,100]}'
END = '{"log":"cap","ev":"end","id":3,"n":6}'


def feed(asm, *lines):
    out = None
    for ln in lines:
        out = asm.feed(parse_line(ln)) or out
    return out


class CaptureTest(unittest.TestCase):
    def test_complete(self):
        c = feed(CaptureAssembler(), HEAD, DATA1, DATA2, END)
        self.assertTrue(c.complete)
        self.assertEqual((c.id, c.unit, c.pre), (3, "10A", 2))
        self.assertAlmostEqual(c.samples[2], 0.96)
        self.assertAlmostEqual(c.peak, 0.96)
        self.assertEqual(c.time_ms(0), -1.0)
        self.assertEqual(c.time_ms(2), 0.0)
        self.assertAlmostEqual(c.above_ms, 1.5)       # 0.96・0.48・-0.064 の 3 点 × 0.5ms
        self.assertAlmostEqual(c.rate_hz, 2000.0)

    def test_negative_peak_keeps_sign(self):
        asm = CaptureAssembler()
        c = feed(asm, HEAD, '{"log":"cap","ev":"data","id":3,"off":0,"d":[0,0,-3000,-100,0,0]}', END)
        self.assertAlmostEqual(c.peak, -0.96)

    def test_missing_row(self):
        c = feed(CaptureAssembler(), HEAD, DATA2, END)
        self.assertFalse(c.complete)
        self.assertEqual(c.missing, 3)
        self.assertEqual(c.samples[:3], [0.0, 0.0, 0.0])

    def test_other_id_and_garbage_are_ignored(self):
        asm = CaptureAssembler()
        self.assertIsNone(feed(asm, DATA1, END))                      # 見出しが無い
        self.assertIsNone(asm.feed({"log": "cmd", "cmd": "avg", "ok": 1}))
        self.assertIsNone(asm.feed(None))
        c = feed(asm, HEAD, '{"log":"cap","ev":"data","id":9,"off":0,"d":[9,9,9]}', DATA1, DATA2, END)
        self.assertTrue(c.complete)
        self.assertIsNone(feed(asm, '{"log":"cap","ev":"head","id":4,"n":999999,"lsb":1}'))

    def test_resend_replaces(self):
        asm = CaptureAssembler()
        self.assertFalse(feed(asm, HEAD, DATA1, END).complete)
        self.assertTrue(feed(asm, HEAD, DATA1, DATA2, END).complete)


class FrameFieldsTest(unittest.TestCase):
    def test_new_fields(self):
        fr = parse_line('{"seq":1,"fw":"0.10.0","ina":{"v":5.0,"i":0.1,"p":0.5,"unit":"1A","avg":64},'
                        '"cap":{"st":1,"id":4},"enc":[]}')
        self.assertEqual((fr.fw, fr.ina.unit, fr.ina.avg, fr.cap_state, fr.cap_id), ("0.10.0", "1A", 64, 1, 4))

    def test_old_firmware(self):
        fr = parse_line('{"seq":1,"ina":{"v":5.0,"i":0.1,"p":0.5},"enc":[]}')
        self.assertEqual((fr.fw, fr.ina.unit, fr.ina.avg, fr.cap_state), (None, None, None, None))


class LinkLogTest(unittest.TestCase):
    def test_keeps_cap_and_cmd_logs_only(self):
        ln = CoreS3Link()
        self.assertFalse(ln._take(HEAD))
        self.assertFalse(ln._take('{"log":"i2c_scan","found":[]}'))
        self.assertFalse(ln._take('{"log":"cmd","cmd":"avg","ok":1}'))
        self.assertTrue(ln._take('{"seq":1,"ina":{"v":5.0,"i":0.1,"p":0.5},"enc":[]}'))
        logs = ln.drain_logs()
        self.assertEqual([lg.kind for lg in logs], ["cap", "cmd"])
        self.assertIsInstance(logs[0], LogLine)
        self.assertEqual(ln.drain_logs(), [])

    def test_send_without_connection(self):
        self.assertFalse(CoreS3Link().send("avg 16"))

    def test_send_over_usb(self):
        class Port:
            def __init__(self):
                self.out = b""

            def write(self, data):
                self.out += data
        ln, port = CoreS3Link(), Port()
        ln._usb = port
        self.assertTrue(ln.send(" cap arm 50 "))
        self.assertEqual(port.out, b"cap arm 50\n")


if __name__ == "__main__":
    unittest.main()
