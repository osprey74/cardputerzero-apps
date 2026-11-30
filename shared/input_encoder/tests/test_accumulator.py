"""input_encoder の単体テスト（CoreS3・pyserial 不要）。

実行: python -m unittest discover -s shared/input_encoder/tests
"""
from __future__ import annotations

import os
import sys
import time
import unittest
from types import SimpleNamespace as E

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))

from input_encoder import CoreS3EncoderInput, EncoderAccumulator, steps_from  # noqa: E402


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


def enc(role, cnt, btn=0, pc=None):
    return E(role=role, cnt=cnt, btn=btn, pc=pc)


class TestAccumulator(unittest.TestCase):
    def setUp(self):
        self.clk = Clock()
        self.acc = EncoderAccumulator(clock=self.clk)

    def feed(self, *encs, dt=0.2):
        self.clk.t += dt
        self.acc.feed(encs)

    def test_rotation_by_cnt_diff(self):
        self.feed(enc("R", 10), enc("B", -3))     # 最初は基準だけ
        self.feed(enc("R", 13), enc("B", -5))
        self.feed(enc("R", 12), enc("B", -5))
        self.assertEqual(self.acc.drain(),
                         {"red_rot": 2, "blue_rot": -2, "red_press": 0, "blue_press": 0})
        self.assertEqual(self.acc.drain()["red_rot"], 0)   # drain でクリア

    def test_press_edge_and_debounce(self):
        self.feed(enc("R", 0, 0))
        self.feed(enc("R", 0, 1))                 # 押下 1
        self.feed(enc("R", 0, 1), dt=0.05)        # 押しっぱなしは数えない
        self.feed(enc("R", 0, 0), dt=0.05)
        self.feed(enc("R", 0, 1), dt=0.05)        # 押下から 0.15 秒後＝チャタリング扱い
        self.feed(enc("R", 0, 0))
        self.feed(enc("R", 0, 1), dt=0.5)         # 押下 2
        out = self.acc.drain()
        self.assertEqual(out["red_press"], 2)
        self.assertEqual(out["blue_press"], 0)

    def test_press_count_fw08(self):
        # FW 0.8.0〜: pc の差を数える。1 フレームに 2 回押しても、間隔が短くても数える
        self.feed(enc("B", 0, 0, pc=4))           # 最初は基準だけ
        self.feed(enc("B", 0, 1, pc=6), dt=0.2)   # 1 フレームに 2 回
        self.feed(enc("B", 0, 1, pc=7), dt=0.05)  # 直後にもう 1 回（デバウンスは掛けない）
        self.feed(enc("B", 0, 0, pc=7))
        self.assertEqual(self.acc.drain()["blue_press"], 3)

    def test_press_count_reset_and_jump(self):
        self.feed(enc("R", 0, 0, pc=50))
        self.feed(enc("R", 0, 0, pc=0))           # CoreS3 再起動で 0 に戻る → 数えない
        self.feed(enc("R", 0, 0, pc=100))         # 異常な大ジャンプ → 数えない
        self.feed(enc("R", 0, 1, pc=101))
        self.assertEqual(self.acc.drain()["red_press"], 1)

    def test_unknown_role_ignored(self):
        self.feed(enc("?", 0))
        self.feed(enc("?", 50, 1))
        self.assertEqual(self.acc.drain(),
                         {"red_rot": 0, "blue_rot": 0, "red_press": 0, "blue_press": 0})

    def test_reset_and_big_jump(self):
        self.feed(enc("R", 500))
        self.acc.reset()                          # つなぎ直し → cnt が 0 に戻っても差にしない
        self.feed(enc("R", 0))
        self.feed(enc("R", 2))
        self.assertEqual(self.acc.drain()["red_rot"], 2)
        self.feed(enc("R", 1000))                 # 異常な大ジャンプは無視
        self.assertEqual(self.acc.drain()["red_rot"], 0)

    def test_missing_encoder_drops_baseline(self):
        self.feed(enc("R", 40))
        self.feed()                               # 抜けた
        self.feed(enc("R", 0))                    # 挿し直し（カウントは 0 から）
        self.feed(enc("R", 1))
        self.assertEqual(self.acc.drain()["red_rot"], 1)
        self.assertEqual(self.acc.seen, {"R"})

    def test_steps_from(self):
        self.assertEqual(steps_from(0, 3, 2), (1, 1))
        self.assertEqual(steps_from(1, 3, 2), (2, 0))
        self.assertEqual(steps_from(0, -3, 2), (-1, -1))
        self.assertEqual(steps_from(0, 5, 0), (5, 0))      # 感度は 1 未満にしない


class TestCoreS3Input(unittest.TestCase):
    def test_no_port_waits_and_closes(self):
        src = CoreS3EncoderInput(port=None, retry=0.05)
        src.start()
        time.sleep(0.1)
        st = src.status()["state"]
        src.close()
        # 開発機（/dev/ttyACM* 無し）では wait、pyserial が無ければ nodata
        self.assertIn(st, ("wait", "nodata", "error"))
        self.assertEqual(src.drain_input()["red_rot"], 0)


if __name__ == "__main__":
    unittest.main()
