"""App16 の Chain Encoder 操作（赤 R / 青 B）による画面遷移のテスト。

実データ（data/*.bin・*.json）を使い、偽の入力源を build_frame に渡して確かめる。
CoreS3・pyserial は不要。

python -m unittest discover -s apps/stellar-map/tests
"""
from __future__ import annotations

import os
import sys
import unittest

_APP = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_REPO = os.path.dirname(os.path.dirname(_APP))
for p in (_REPO, os.path.join(_APP, "tools"), os.path.join(_APP, "sidecar")):
    if p not in sys.path:
        sys.path.insert(0, p)

import stellar_sidecar as sc  # noqa: E402
from shared.star_catalog import (load_catalog, load_constellation_groups,  # noqa: E402
                                 load_constellation_lines, load_constellation_names,
                                 load_dso)

_HAS_DATA = os.path.exists(os.path.join(_APP, "data", "stars.bin"))


class FakeEnc:
    """drain_input() で決まった入力を 1 回だけ返す偽の入力源。"""

    def __init__(self):
        self.next = dict(sc._NO_INPUT)

    def push(self, **kw):
        self.next = dict(sc._NO_INPUT, **kw)

    def drain_input(self):
        out, self.next = self.next, dict(sc._NO_INPUT)
        return out

    def status(self):
        return {"state": "ok", "detail": "fake"}


@unittest.skipUnless(_HAS_DATA, "data/stars.bin が無い（tools/build_*.py を先に実行）")
class TestEncoderNav(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        args = sc.build_parser().parse_args(
            ["--lat", "43.06", "--lon", "141.35", "--dt", "2026-11-30T21:00:00",
             "--gnss", "off", "--ephem", "lite", "--enc-sensitivity", "2"])
        cls.args = args
        cls.cat = load_catalog(args.data)
        cls.lines = load_constellation_lines(args.data)
        cls.cnames = load_constellation_names(args.data, cls.cat)
        cls.groups = load_constellation_groups(args.data, cls.cat)
        cls.bstars = sc._bright_star_catalog(cls.cat, cls.groups)
        dsos, dso_names, _m = load_dso(args.data)
        cls.dsos = sc.messier_only(dsos, dso_names)

    def setUp(self):
        self.enc = FakeEnc()
        self.state = {"mode": "MAP", "cursor": 0, "selected": 0, "rot": 0,
                      "czoom": 1.0, "zrot": 0, "pcursor": 0, "pselected": 0, "prot": 0,
                      "pzoom": 1.0, "pzrot": 0}
        self.bcache = {"bodies": None, "t": None}
        self.scache = {"sky": None, "t": None}

    def step(self, **kw):
        self.enc.push(**kw)
        return sc.build_frame(self.args, self.cat, self.lines, self.dsos, self.cnames,
                              self.groups, self.bstars, None, self.bcache, self.scache,
                              self.state, None, self.enc)

    def test_constellation_flow(self):
        self.step()
        self.assertEqual(self.state["mode"], "MAP")
        self.step(red_press=1)
        self.assertEqual(self.state["mode"], "LIST")
        self.step(red_rot=5)                    # 感度 2 → 2 行進み、端数 1 を持ち越す
        self.assertEqual(self.state["cursor"], 2)
        self.step(red_rot=1)                    # 持ち越しと合わせて 1 行
        self.assertEqual(self.state["cursor"], 3)
        self.step(red_rot=-8)                   # 先頭より戻ると末尾へ回り込む
        self.assertEqual(self.state["cursor"], len(self.groups) - 1)
        sc_ = self.step(blue_press=1)
        self.assertEqual(self.state["mode"], "ZOOM")
        self.assertEqual(self.state["selected"], len(self.groups) - 1)
        self.assertEqual(sc_["meta"]["mode"], "ZOOM")
        self.step(blue_rot=2)                   # 青回転で拡大
        self.assertGreater(self.state["czoom"], 1.0)
        self.step(blue_press=1)
        self.assertEqual(self.state["mode"], "LIST")
        self.step(red_press=1)
        self.assertEqual(self.state["mode"], "MAP")

    def test_planet_flow(self):
        self.step(blue_press=1)
        self.assertEqual(self.state["mode"], "PLIST")
        self.step(blue_rot=2)
        self.assertEqual(self.state["pcursor"], 1)
        self.step(red_press=1)
        self.assertEqual(self.state["mode"], "PZOOM")
        self.step(red_press=1)
        self.assertEqual(self.state["mode"], "PLIST")
        self.step(blue_press=1)
        self.assertEqual(self.state["mode"], "MAP")

    def test_enc_meta_and_off(self):
        self.assertEqual(sc._enc_meta(self.enc)["state"], "ok")
        self.assertEqual(sc._enc_meta(None)["state"], "off")
        args = sc.build_parser().parse_args(["--enc-source", "off"])
        self.assertIsNone(sc.make_encoder_input(args, None))


if __name__ == "__main__":
    unittest.main()
