"""星座盤の HDMI 用シーン ― 1920×1080 などの大画面向けに詳細な全天図を組む。

LCD 用の `scene.build_scene`（320×170・3 クラスの四角ドット）とは別に、HDMI 接続時の
「プラネタリウム表示」を組む（HANDOFF §3 App16「HDMI フルスクリーンモード」）。
天体計算・投影・色・大きさ・ラベル配置は**すべてここで決め**、UI は描くだけ（LCD と同じ方針）。

- 恒星は既定で 5.5 等まで。半径は等級から連続的に、色は色指数 B−V から決める
- 明るい恒星の固有名・星座名（ラテン語）・惑星・月・Messier 天体にラベルを付け、
  重なるラベルは優先度の低いほうを省く（惑星・月 ＞ 恒星（明るい順）＞ 星座名 ＞ DSO）
- 向きは固定（既定は南が下＝南を向いて見上げた向き）。HDMI のモニタは机上に置くため、
  本体の方位で回すことはしない

レイアウト: 左に直径 h−2·margin の円形全天図、右の残りを UI が `meta` から情報パネルとして描く。
"""
from __future__ import annotations

import math
from datetime import timedelta

from .catalog import IAU_LATIN
from .transform import altaz_to_plot_xy, julian_date, lst_deg, radec_to_altaz

COL_HORIZON = [70, 78, 84]
COL_ALTGRID = [28, 34, 40]
COL_LINE = [40, 96, 120]
COL_CNAME = [130, 140, 110]
COL_STARNAME = [170, 180, 195]
COL_DIR = [255, 165, 0]
COL_PLANET = [255, 215, 120]
COL_MOON = [235, 235, 215]
COL_DSO = {1: [210, 120, 200], 2: [120, 200, 160], 3: [200, 200, 120], 4: [220, 160, 110]}
COL_DSO_OTHER = [170, 120, 170]

# 1080 行のときのフォント高[px]。他の解像度では h/1080 倍する。
_FONT_1080 = {"sm": 15, "md": 18, "lg": 22, "xl": 30, "title": 44}


def star_radius(mag: float, scale: float = 1.0) -> float:
    """等級 → 半径[px]（1080 行基準）。−1.5 等で約 6.5px、5.5 等で 1px。"""
    return max(1.0, 5.0 - 0.75 * mag) * scale


def star_color(ci: float, mag: float) -> list[int]:
    """色指数 B−V と等級から色を決める（青白〜白〜黄〜橙・暗い星ほど暗く）。"""
    if ci is None or math.isnan(ci):
        ci = 0.6
    stops = [(-0.3, (155, 185, 255)), (0.0, (205, 220, 255)), (0.4, (250, 250, 255)),
             (0.8, (255, 240, 205)), (1.2, (255, 215, 160)), (1.8, (255, 180, 120))]
    if ci <= stops[0][0]:
        c = stops[0][1]
    elif ci >= stops[-1][0]:
        c = stops[-1][1]
    else:
        for (x0, c0), (x1, c1) in zip(stops, stops[1:]):
            if x0 <= ci <= x1:
                t = (ci - x0) / (x1 - x0)
                c = tuple(c0[i] + (c1[i] - c0[i]) * t for i in range(3))
                break
    k = 1.0 if mag <= 2.0 else max(0.45, 1.0 - (mag - 2.0) * 0.16)
    return [int(v * k) for v in c]


def _star_names(cat) -> dict[int, str]:
    """星表の添字 → 表示名。同じ星に複数の名前があれば短いほう（"Acrab B" 等は除く）。"""
    out: dict[int, str] = {}
    for name, idx in getattr(cat, "named", {}).items():
        if any(ch.isdigit() for ch in name) or name.endswith((" A", " B", " C")):
            continue
        cur = out.get(idx)
        if cur is None or len(name) < len(cur):
            out[idx] = name
    return out


def compute_sky_hdmi(dt_local, tz: float, lat: float, lon: float, *, cat, lines=None,
                     dsos=None, dso_names=None, cnames=None, mag_view: float = 5.5) -> dict:
    """HDMI 用に可視天体の alt/az を求める（heading 非依存）。恒星は名前と色指数も持つ。"""
    dt_utc = dt_local - timedelta(hours=tz)
    jd = julian_date(dt_utc.year, dt_utc.month, dt_utc.day,
                     dt_utc.hour, dt_utc.minute, dt_utc.second)
    lst = lst_deg(jd, lon)
    names = _star_names(cat)

    sky_lines = []
    for ha, hb in lines or []:
        sa, sb = cat.by_hip(ha), cat.by_hip(hb)
        if not sa or not sb:
            continue
        aa, za = radec_to_altaz(sa.ra_deg, sa.dec_deg, lat, lst)
        ab, zb = radec_to_altaz(sb.ra_deg, sb.dec_deg, lat, lst)
        if aa < 0 and ab < 0:
            continue
        if aa < 0 or ab < 0:                 # 地平線をまたぐ線は地平線で切る（近似）
            if aa < 0:
                aa, za, ab, zb = ab, zb, aa, za
            t = aa / (aa - ab)
            dz = ((zb - za + 540.0) % 360.0) - 180.0
            ab, zb = 0.0, (za + dz * t) % 360.0
        sky_lines.append((aa, za, ab, zb))

    sky_stars = []
    for i, st in enumerate(cat.stars):
        if st.mag > mag_view:
            break                            # stars は等級昇順
        alt, az = radec_to_altaz(st.ra_deg, st.dec_deg, lat, lst)
        if alt < 0:
            continue
        sky_stars.append((alt, az, st.mag, st.ci, names.get(i)))

    sky_dso = []
    for i, o in enumerate(dsos or []):
        alt, az = radec_to_altaz(o.ra_deg, o.dec_deg, lat, lst)
        if alt < 0:
            continue
        nm = (dso_names or {}).get(str(i))
        sky_dso.append((alt, az, o.type, nm if nm and nm.startswith("M") and nm[1:].isdigit() else None))

    sky_cnames = []
    for label, ra, dec in cnames or []:
        alt, az = radec_to_altaz(ra, dec, lat, lst)
        if alt < 3:
            continue
        sky_cnames.append((alt, az, IAU_LATIN.get(label, label)))

    return {"lines": sky_lines, "stars": sky_stars, "dso": sky_dso, "cnames": sky_cnames}


class _Placer:
    """ラベルの重なりを避ける（置いた矩形と交わるラベルは捨てる）。"""

    def __init__(self, w: int, h: int, clip=None):
        self.w, self.h = w, h
        self.clip = clip                     # (cx, cy, r): この円の内側だけに置く
        self.boxes: list[tuple[int, int, int, int]] = []

    def try_place(self, x: int, y: int, text: str, size: int) -> bool:
        bw, bh = int(len(text) * size * 0.62) + 2, size + 2
        box = (x, y, x + bw, y + bh)
        if box[0] < 0 or box[1] < 0 or box[2] > self.w or box[3] > self.h:
            return False
        if self.clip is not None:
            cx, cy, r = self.clip
            for px, py in ((box[0], box[1]), (box[2], box[1]), (box[0], box[3]), (box[2], box[3])):
                if (px - cx) ** 2 + (py - cy) ** 2 > r * r:
                    return False
        for b in self.boxes:
            if not (box[2] <= b[0] or box[0] >= b[2] or box[3] <= b[1] or box[1] >= b[3]):
                return False
        self.boxes.append(box)
        return True

    def block(self, x: int, y: int, r: float) -> None:
        """天体の点そのものをラベルが覆わないよう予約する。"""
        r = int(r) + 1
        self.boxes.append((x - r, y - r, x + r, y + r))


def build_hdmi_scene(dt_local, tz: float, lat: float, lon: float, *, sky: dict,
                     bodies=None, w: int = 1920, h: int = 1080, mirror_ew: bool = True,
                     heading: float = 180.0, star_label_mag: float = 2.2,
                     mag_view: float = 5.5) -> dict:
    """HDMI 用の Scene（`kind: "hdmi"`）を返す。座標は w×h の整数画素。"""
    s = h / 1080.0
    fonts = {k: max(9, round(v * s)) for k, v in _FONT_1080.items()}
    margin = round(40 * s)
    R = h // 2 - margin
    CX, CY = margin + R, h // 2
    placer = _Placer(w, h, clip=(CX, CY, R + round(30 * s)))

    def proj(alt, az, r=R):
        x, y = altaz_to_plot_xy(alt, az, CX, CY, r, mirror_ew, heading)
        return round(x), round(y)

    # 高度 30°・60° の補助円（半径は投影と同じ線形）
    alt_rings = [round(R * (1.0 - a / 90.0)) for a in (30, 60)]

    out_lines = []
    for aa, za, ab, zb in sky["lines"]:
        out_lines.append([*proj(aa, za), *proj(ab, zb)])

    stars, labels = [], []
    planets_meta = []
    moon_meta = None

    # 惑星・月を先に（ラベル優先度が最も高い）
    body_pts = []
    if bodies:
        for p in bodies.get("planets", []):
            planets_meta.append({"name": p["name"], "alt": round(p["alt"], 1),
                                 "az": round(p["az"], 1), "mag": round(p.get("mag", 0.0), 1)})
            if p["alt"] < 0:
                continue
            x, y = proj(p["alt"], p["az"])
            r = max(3.0, star_radius(p.get("mag", 0.0), s))
            body_pts.append([x, y, round(r, 1), *COL_PLANET])
            placer.block(x, y, r)
            if placer.try_place(x + int(r) + 4, y - fonts["lg"] // 2, p["name"], fonts["lg"]):
                labels.append([x + int(r) + 4, y - fonts["lg"] // 2, p["name"], "lg", *COL_PLANET])
        mo = bodies.get("moon")
        if mo:
            moon_meta = {"frac": mo["frac"], "waxing": mo["waxing"], "phase": mo["phase"],
                         "alt": round(mo["alt"], 1), "az": round(mo["az"], 1)}
            if mo["alt"] >= 0:
                x, y = proj(mo["alt"], mo["az"])
                r = round(9 * s, 1)
                body_pts.append([x, y, r, *COL_MOON])
                placer.block(x, y, r)
                if placer.try_place(x + int(r) + 4, y - fonts["lg"] // 2, "Moon", fonts["lg"]):
                    labels.append([x + int(r) + 4, y - fonts["lg"] // 2, "Moon", "lg", *COL_MOON])

    # 恒星（明るい順＝ラベルも明るい順に優先）
    named_cands = []
    for alt, az, mag, ci, name in sky["stars"]:
        x, y = proj(alt, az)
        r = star_radius(mag, s)
        stars.append([x, y, round(r, 1), *star_color(ci, mag)])
        if name and mag <= star_label_mag:
            named_cands.append((x, y, r, name))
            placer.block(x, y, r)
    for x, y, r, name in named_cands:
        lx, ly = x + int(r) + 3, y - fonts["sm"] // 2
        if placer.try_place(lx, ly, name, fonts["sm"]):
            labels.append([lx, ly, name, "sm", *COL_STARNAME])

    cnames = []
    for alt, az, text in sky["cnames"]:
        x, y = proj(alt, az)
        x -= int(len(text) * fonts["md"] * 0.31)
        if placer.try_place(x, y, text, fonts["md"]):
            cnames.append([x, y, text])

    dso = []
    for alt, az, typ, name in sky["dso"]:
        x, y = proj(alt, az)
        col = COL_DSO.get(typ, COL_DSO_OTHER)
        dso.append([x, y, round(4 * s, 1), *col])
        if name and placer.try_place(x + round(6 * s), y - fonts["sm"] // 2, name, fonts["sm"]):
            labels.append([x + round(6 * s), y - fonts["sm"] // 2, name, "sm", *col])

    dirs = []
    for t, az in (("N", 0.0), ("E", 90.0), ("S", 180.0), ("W", 270.0)):
        x, y = altaz_to_plot_xy(0.0, az, CX, CY, R + round(20 * s), mirror_ew, heading)
        dirs.append([round(x) - fonts["xl"] // 3, round(y) - fonts["xl"] // 2, t])

    up = [p for p in planets_meta if p["alt"] >= 0]
    return {
        "kind": "hdmi", "w": w, "h": h, "fonts": fonts,
        "circle": [CX, CY, R], "circle_color": COL_HORIZON,
        "alt_rings": alt_rings, "ring_color": COL_ALTGRID,
        "dirs": dirs, "dir_color": COL_DIR,
        "lines": out_lines, "line_color": COL_LINE,
        "dso": dso,
        "stars": stars,
        "bodies": body_pts,
        "cnames": cnames, "cname_color": COL_CNAME,
        "labels": labels,
        "panel_x": CX + R + round(70 * s),
        "meta": {
            "time_local": dt_local.strftime("%Y-%m-%d %H:%M"),
            "tz": tz, "lat": lat, "lon": lon, "mag_view": mag_view,
            "view_heading": heading % 360.0, "mirror_ew": mirror_ew,
            "moon": moon_meta, "planets": planets_meta,
            "counts": {"stars": len(stars), "lines": len(out_lines), "dso": len(dso),
                       "constellations": len(sky["cnames"]), "planets": len(up)},
        },
    }
