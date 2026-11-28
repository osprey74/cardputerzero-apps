"""App16 HDMI 出力の単体テスト（データファイル不要・架空の小さな星表を使う）。

python -m unittest discover -s apps/stellar-map/tests
"""
from __future__ import annotations

import os
import sys
import unittest
from datetime import datetime

_APP = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_REPO = os.path.dirname(os.path.dirname(_APP))
for p in (_REPO, os.path.join(_APP, "tools"), os.path.join(_APP, "sidecar"),
          os.path.join(_APP, "ui_fb")):
    if p not in sys.path:
        sys.path.insert(0, p)

from shared.star_catalog.catalog import Star, StarCatalog  # noqa: E402
from shared.star_catalog.scene_hdmi import (_Placer, build_hdmi_scene,  # noqa: E402
                                            compute_sky_hdmi, star_color, star_radius)


def _sky(stars):
    """alt/az を直接与えた sky 辞書（compute_sky_hdmi の出力と同じ形）。"""
    return {"lines": [], "dso": [], "cnames": [],
            "stars": [(alt, az, mag, 0.6, name) for alt, az, mag, name in stars]}


class TestHdmiScene(unittest.TestCase):
    DT = datetime(2026, 11, 28, 21, 0)

    def build(self, stars, **kw):
        return build_hdmi_scene(self.DT, 9.0, 43.06, 141.35, sky=_sky(stars), **kw)

    def test_orientation_south_down_east_left(self):
        # 既定（heading=180・mirror_ew=True）は南が下・東が左（南を向いて見上げた向き）
        sc = self.build([(0.0, 180.0, 1.0, None), (0.0, 90.0, 1.0, None)])
        cx, cy, r = sc["circle"]
        (sx, sy, *_), (ex, ey, *_) = sc["stars"]
        self.assertAlmostEqual(sx, cx, delta=1)
        self.assertAlmostEqual(sy, cy + r, delta=1)
        self.assertAlmostEqual(ex, cx - r, delta=1)
        self.assertAlmostEqual(ey, cy, delta=1)

    def test_zenith_at_center_and_size(self):
        sc = self.build([(90.0, 0.0, 0.0, None)], w=1280, h=720)
        self.assertEqual((sc["w"], sc["h"]), (1280, 720))
        cx, cy, _r = sc["circle"]
        self.assertEqual(sc["stars"][0][:2], [cx, cy])
        self.assertGreater(sc["panel_x"], cx)

    def test_labels_do_not_overlap(self):
        # 同じ場所に固有名つきの明るい星を並べても、ラベル同士は重ならない
        stars = [(45.0 + i * 0.3, 200.0, 0.5, f"Star{i}") for i in range(20)]
        sc = self.build(stars)
        fs = sc["fonts"]
        boxes = []
        for x, y, t, size, *_ in sc["labels"]:
            boxes.append((x, y, x + len(t) * fs[size] * 0.62, y + fs[size]))
        self.assertGreater(len(boxes), 0)
        self.assertLess(len(boxes), 20)
        for i, a in enumerate(boxes):
            for b in boxes[i + 1:]:
                self.assertTrue(a[2] <= b[0] or b[2] <= a[0] or a[3] <= b[1] or b[3] <= a[1],
                                f"overlap {a} {b}")

    def test_planets_listed_even_below_horizon(self):
        bodies = {"planets": [{"name": "Saturn", "alt": 40.0, "az": 200.0, "mag": 0.6},
                              {"name": "Mars", "alt": -10.0, "az": 50.0, "mag": 1.0}],
                  "moon": {"alt": 20.0, "az": 100.0, "frac": 0.5, "waxing": True,
                           "phase": "First"}}
        sc = build_hdmi_scene(self.DT, 9.0, 43.06, 141.35, sky=_sky([]), bodies=bodies)
        names = [p["name"] for p in sc["meta"]["planets"]]
        self.assertEqual(names, ["Saturn", "Mars"])
        self.assertEqual(sc["meta"]["counts"]["planets"], 1)
        self.assertEqual(len(sc["bodies"]), 2)          # 地平線上の Saturn と月だけ描く
        self.assertIn("Moon", [lb[2] for lb in sc["labels"]])

    def test_star_style(self):
        self.assertGreater(star_radius(-1.0), star_radius(3.0))
        self.assertEqual(star_radius(6.0), 1.0)
        blue, red = star_color(-0.2, 1.0), star_color(1.6, 1.0)
        self.assertGreater(blue[2], blue[0])
        self.assertGreater(red[0], red[2])
        self.assertGreater(sum(star_color(0.6, 1.0)), sum(star_color(0.6, 5.0)))

    def test_compute_sky_hdmi_with_catalog(self):
        # 北極星付近（赤緯 +89°）は札幌で常に地平線上・名前つき
        cat = StarCatalog([Star(11767, 37.95, 89.26, 2.0, 0.6),
                           Star(1, 0.0, -80.0, 3.0, 0.0)], {"Polaris": 0}, {})
        sky = compute_sky_hdmi(self.DT, 9.0, 43.06, 141.35, cat=cat)
        self.assertEqual(len(sky["stars"]), 1)
        self.assertEqual(sky["stars"][0][4], "Polaris")
        self.assertAlmostEqual(sky["stars"][0][0], 43.06, delta=1.5)

    def test_placer_respects_clip_circle(self):
        pl = _Placer(1920, 1080, clip=(540, 540, 100))
        self.assertTrue(pl.try_place(540, 540, "Vega", 15))
        self.assertFalse(pl.try_place(900, 540, "Far", 15))


class TestLcdLabels(unittest.TestCase):
    def test_label_boxes(self):
        from shared.star_catalog.scene import _LabelBoxes
        lb = _LabelBoxes(320, 170)
        self.assertTrue(lb.add(10, 10, "Orion"))
        self.assertFalse(lb.add(12, 12, "Lyra"))        # 重なりは置かない
        self.assertTrue(lb.add(10, 30, "Lyra"))
        self.assertFalse(lb.add(300, 10, "Andromeda"))  # 画面外にはみ出すものも置かない

    def test_messier_only(self):
        from shared.star_catalog.scene import messier_only
        dsos = ["a", "b", "c", "d"]
        names = {"0": "M31", "1": "NGC869", "3": "M42"}
        self.assertEqual(messier_only(dsos, names), ["a", "d"])
        self.assertEqual(messier_only(dsos, None), [])


class TestHdmiCommand(unittest.TestCase):
    def test_parse(self):
        from stellar_sidecar import _parse_hdmi_cmd
        self.assertEqual(_parse_hdmi_cmd("hdmi on 1920 1080"), (1920, 1080))
        self.assertIsNone(_parse_hdmi_cmd("hdmi off"))
        self.assertIsNone(_parse_hdmi_cmd("hdmi on x y"))
        self.assertIsNone(_parse_hdmi_cmd("hdmi on 10 10"))


class TestRender(unittest.TestCase):
    def test_render_frame_kinds(self):
        from render_scene import render_frame, render_help, render_status
        sc = build_hdmi_scene(datetime(2026, 11, 28, 21), 9.0, 43.06, 141.35,
                              sky=_sky([(30.0, 100.0, 1.0, "Vega")]))
        self.assertEqual(render_frame(sc).size, (1920, 1080))
        lcd = {"w": 320, "h": 170, "labels": [[6, 3, "CONSTELLATIONS", 79, 195, 247]],
               "rects": [[4, 18, 312, 12, 38, 66, 104]], "meta": {"mode": "LIST"}}
        self.assertEqual(render_frame({"kind": "lcd", "scene": lcd}, (1920, 1080)).size,
                         (1920, 1080))
        self.assertEqual(render_frame({"kind": "help", "show": {}}, (1280, 720)).size,
                         (1280, 720))
        self.assertEqual(render_help().size, (320, 170))
        self.assertEqual(render_status({"meta": {"heading": 90}}, (1920, 1080), "ZOOM").size,
                         (320, 170))

    def test_fb_bytes_stride(self):
        from PIL import Image
        from stellar_fb import to_fb_bytes
        img = Image.new("RGB", (4, 2), (255, 0, 0))
        self.assertEqual(len(to_fb_bytes(img, 16, 8)), 16)
        self.assertEqual(len(to_fb_bytes(img, 16, 10)), 20)       # 行末の余りを埋める
        raw = to_fb_bytes(img, 32, 16)
        self.assertEqual(raw[:4], bytes([0, 0, 255, 255]))         # XRGB8888 は BGRA の順


if __name__ == "__main__":
    unittest.main()
