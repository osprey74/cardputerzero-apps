"""rangetest（フレーム解読・通番・距離・CSV/GPX）のテスト。
python -m unittest discover -s apps/lora-mesh-node/tests　座標はすべて架空の値。"""
import csv
import os
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET

HERE = os.path.dirname(__file__)
sys.path.insert(0, os.path.join(HERE, "..", "src"))

from rangetest import FLAG_FIX, FLAG_HOME, FRAME, SeqCounter, Session, crc8, decode, haversine  # noqa: E402


def frame(seq, flags=FLAG_FIX, lat=35.0, lon=135.0):
    b = FRAME.pack(1, flags, seq, round(lat * 1e7), round(lon * 1e7), 1765000000, 0)
    return b[:15] + bytes([crc8(b[:15])])


class DecodeTest(unittest.TestCase):
    def test_crc_matches_known_frame(self):
        # 多項式 0x07・初期値 0 の CRC-8（Nostos nostos_frame.h と同じ）の既知値
        self.assertEqual(crc8(b"123456789"), 0xF4)

    def test_decode(self):
        fr = decode(frame(7, lat=35.5, lon=-135.25))
        self.assertEqual(fr["seq"], 7)
        self.assertAlmostEqual(fr["lat"], 35.5)
        self.assertAlmostEqual(fr["lon"], -135.25)

    def test_no_fix_has_no_position(self):
        self.assertIsNone(decode(frame(1, flags=0))["lat"])

    def test_reject_bad(self):
        b = bytearray(frame(1))
        b[5] ^= 1
        self.assertIsNone(decode(bytes(b)))
        self.assertIsNone(decode(frame(1)[:15]))


class SeqTest(unittest.TestCase):
    def test_wrap_and_loss(self):
        s = SeqCounter()
        out = [s.feed(x) for x in (250, 251, 253, 255, 0, 1)]
        self.assertEqual(out, [250, 251, 253, 255, 256, 257])
        self.assertEqual((s.received, s.expected, s.missed), (6, 8, 2))

    def test_duplicate_and_restart(self):
        s = SeqCounter()
        self.assertEqual([s.feed(x) for x in (40, 40, 41, 0, 1)], [40, None, 41, 42, 43])
        self.assertEqual((s.restarts, s.missed), (1, 0))


class SessionTest(unittest.TestCase):
    def test_csv_gpx_and_analyzer(self):
        me = {"lat": 35.0 + 500 / 111195, "lon": 135.0, "alt": 12.0}
        with tempfile.TemporaryDirectory() as d:
            s = Session(d, stamp="t")
            for i in range(5):
                s.on_position({"lat": 35.0 + (100 + i * 100) / 111195, "lon": 135.0}, t=1765000000 + i * 10)
                if i != 2:
                    s.on_packet(frame(i + 1), -90.0 - i, 3.0, True, me=me, t=1765000000 + i * 10)
            s.on_packet(frame(9, flags=FLAG_FIX | FLAG_HOME, lat=36.0), -80, 5, True, me=me)  # HOME は位置に使わない
            s.on_packet(b"\x00" * 16, -80, 5, True, me=me)
            gpx_mid = open(s.base + ".gpx", encoding="utf-8").read()
            ET.fromstring(gpx_mid)                                 # 閉じる前でも XML として正しい
            s.close()
            self.assertAlmostEqual(s.last["dist"], 500, delta=1)
            self.assertEqual(s.tx_pos, (35.0, 135.0))
            self.assertEqual(s.bad, 1)
            rows = list(csv.DictReader(open(s.base + ".csv", encoding="utf-8")))
            self.assertEqual([r["payload"] for r in rows], ["1", "2", "4", "5", "9"])
            self.assertEqual(len(ET.parse(s.base + ".gpx").getroot().findall(".//{*}trkpt")), 5)
            # 解析ツールが --fixed なしでそのまま読めること（matplotlib が無い環境では飛ばす）
            tool = os.path.join(HERE, "..", "tools", "rangetest_analyze.py")
            r = subprocess.run([sys.executable, tool, "--csv", s.base + ".csv", "--gpx", s.base + ".gpx",
                                "--out-dir", os.path.join(d, "out"), "--interval", "10"],
                               capture_output=True, text=True, encoding="utf-8")
            if "No module named" in r.stderr:
                self.skipTest("matplotlib/numpy が無い")
            self.assertEqual(r.returncode, 0, r.stderr)

    def test_haversine(self):
        self.assertAlmostEqual(haversine(35.0, 135.0, 35.0 + 1 / 111.195, 135.0), 1000, delta=1)


if __name__ == "__main__":
    unittest.main()
