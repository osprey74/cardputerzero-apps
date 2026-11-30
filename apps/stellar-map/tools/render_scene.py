#!/usr/bin/env python3
"""App 16 星座盤 ― Scene JSON を PNG に描く（サイドカー↔UI プロトコルの PC 検証）。

`sidecar/stellar_sidecar.py` が出す Scene JSON を**天体計算を一切せず**プリミティブだけから
描画する。これが成立すれば「Python サイドカーが Scene を吐き、UI は描くだけ」という
Rust/LVGL 側の実装が妥当だと確認できる。描画は実機方針どおり **等倍・AA 無し・四角**。

使い方:
  python ../sidecar/stellar_sidecar.py --dt 2026-07-08T03:30 | python render_scene.py
  python render_scene.py --in scene.json --out ../poc/out/scene.png
"""
from __future__ import annotations

import argparse
import functools
import json
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

COL_BG = (0, 0, 0)
COL_ACCENT = (0, 220, 255)
COL_TEXT = (235, 235, 235)
COL_LABEL = (150, 150, 150)


@functools.lru_cache(maxsize=1)
def _fonts():
    """等幅フォントを一度だけ読み込む（Windows=Consolas / Linux・実機=DejaVu Sans Mono）。"""
    for name in ("consola.ttf", "DejaVuSansMono.ttf"):
        try:
            return ImageFont.truetype(name, 11), ImageFont.truetype(name, 9)
        except OSError:
            continue
    f = ImageFont.load_default()
    return f, f


def draw_square(d, x, y, side, col):
    ix, iy = int(x), int(y)
    if side <= 1:
        box = [ix, iy, ix, iy]
    elif side == 2:
        box = [ix, iy, ix + 1, iy + 1]
    else:
        box = [ix - 1, iy - 1, ix + 1, iy + 1]
    d.rectangle(box, fill=col)


def _gnss_line(g):
    """情報パネルの GNSS 状態行 (文字列, 色)。meta に gnss が無い旧 Scene は従来表示。"""
    if not g:
        return "from Scene JSON", COL_LABEL
    st, src = g.get("state"), g.get("source")
    if st == "fix":
        n = g.get("sats")
        return (f"GPS fix {n} sat" if n is not None else "GPS fix"), (0, 200, 80)
    tail = {"last": "last fix", "config": "config", "default": "default",
            "gnss": "last fix"}.get(src, "")
    if st == "search":
        return f"GPS search ({tail})", (255, 165, 0)
    if st == "nodata":
        if g.get("stalled"):                      # GPS からデータが来ない（Cap 無し・GPS の不調）
            return f"GPS no data ({tail})", (255, 80, 80)
        return f"GPS wait ({tail})", COL_LABEL    # 起動直後の受信待ち
    return f"pos: {tail}", COL_LABEL


def render_scene(scene: dict) -> Image.Image:
    w, h = scene.get("w", 320), scene.get("h", 170)
    img = Image.new("RGB", (w, h), COL_BG)
    d = ImageDraw.Draw(img)
    d.fontmode = "1"          # 実機同様 AA 無し（bilevel）文字
    font, font_sm = _fonts()

    for x, y, w, h, r, g, b in scene.get("rects", []):     # 塗り矩形（背景・最初に）
        d.rectangle([x, y, x + w - 1, y + h - 1], fill=(r, g, b))

    ch = scene.get("chrome", {})
    if ch.get("circle") and ch["circle"][2] > 0:
        cx, cy, r = ch["circle"]
        cc = tuple(ch.get("circle_color", [60, 66, 70]))
        d.ellipse([cx - r, cy - r, cx + r, cy + r], outline=cc)
        if ch.get("cross", True):
            d.line([cx - r, cy, cx + r, cy], fill=cc)
            d.line([cx, cy - r, cx, cy + r], fill=cc)
        dc = tuple(ch.get("dir_color", [255, 165, 0]))
        for x, y, t in ch.get("dirs", []):
            d.text((x, y), t, fill=dc, font=font_sm)

    lc = tuple(scene.get("line_color", [40, 90, 110]))
    for x1, y1, x2, y2 in scene.get("lines", []):
        d.line([x1, y1, x2, y2], fill=lc)

    for x, y, side, r, g, b in scene.get("dso", []):     # DSO（恒星の下に）
        draw_square(d, x, y, side, (r, g, b))
    cnc = tuple(scene.get("cname_color", [120, 130, 110]))
    for x, y, text in scene.get("cnames", []):           # 星座名（恒星の下に）
        d.text((x, y), text, fill=cnc, font=font_sm)
    for x, y, side, r, g, b in scene.get("points", []):
        draw_square(d, x, y, side, (r, g, b))
    for x, y, r, g, b in scene.get("crosses", []):        # 1 等星の目印 = 3×3 十字
        d.line([x - 1, y, x + 1, y], fill=(r, g, b))
        d.line([x, y - 1, x, y + 1], fill=(r, g, b))

    for x, y, t, r, g, b in scene.get("labels", []):
        d.text((x, y), t, fill=(r, g, b), font=font_sm)

    # 情報パネル（meta から）。UI 側の描画例。MAP モードのみ（LIST/ZOOM は labels/rects）。
    meta = scene.get("meta", {})
    if meta.get("mode", "MAP") != "MAP":
        return img
    px = 174
    d.line([170, 0, 170, h], fill=(60, 66, 70))
    d.text((px, 6), "STELLAR MAP", fill=COL_ACCENT, font=font)
    d.text((px, 24), meta.get("time_local", ""), fill=COL_TEXT, font=font)
    d.text((px, 40), f"lat {meta.get('lat', 0):+.2f}", fill=COL_TEXT, font=font)
    d.text((px, 54), f"lon {meta.get('lon', 0):+.2f}", fill=COL_TEXT, font=font)
    d.text((px, 138), f"heading {meta.get('heading', 0):.0f}", fill=COL_ACCENT, font=font_sm)
    if (meta.get("enc") or {}).get("state") == "ok":       # CoreS3 のエンコーダを受信中
        d.text((px + 96, 138), "knob", fill=(0, 200, 80), font=font_sm)
    c = meta.get("counts", {})
    d.text((px, 72), f"stars: {c.get('stars', 0)}", fill=(0, 200, 80), font=font_sm)
    d.text((px, 84), f"lines: {c.get('lines', 0)}  dso: {c.get('dso', 0)}",
           fill=COL_LABEL, font=font_sm)
    d.text((px, 96), f"planets up: {c.get('planets', 0)}", fill=(255, 215, 120), font=font_sm)
    mo = meta.get("moon")
    if mo:
        wax = "wax" if mo.get("waxing") else "wan"
        d.text((px, 108), f"Moon {mo.get('frac', 0) * 100:.0f}% {wax}",
               fill=(225, 225, 205), font=font_sm)
    d.text((px, 126), *_gnss_line(meta.get("gnss")), font=font_sm)
    d.text((px, 150), "H: keys / credits", fill=COL_LABEL, font=font_sm)
    return img


# 操作キーの一覧（LCD のヘルプ画面と HDMI の情報パネルで共用）。
# (キー表記, 説明, レイヤ名 or None)。レイヤ名があれば ON/OFF を添える。
KEY_HELP = [
    ("Enter", "constellation list / zoom", None),
    ("Tab", "planets & bright stars", None),
    ("F / X", "move up / down, zoom in / out", None),
    ("Esc", "back", None),
    ("L", "constellation lines", "lines"),
    ("C", "constellation names", "cnames"),
    ("P", "planet / star names", "labels"),
    ("D", "deep-sky objects", "dso"),
    ("S", "screenshot", None),
    ("H", "this help", None),
    ("Q", "quit", None),
]
CREDITS = [("HYG v4.1", "CC BY-SA 4.0"), ("OpenNGC", "CC BY-SA 4.0"),
           ("Stellarium", "lines: MIT"), ("Ephemeris", "JPL/Schlyter")]


def _onoff(show, layer):
    if not layer or show is None:
        return "", COL_LABEL
    return ("ON", (0, 200, 80)) if show.get(layer, True) else ("off", (120, 120, 120))


def render_help(show=None, k: int = 1, out_size=None) -> Image.Image:
    """キー一覧とデータの出典（H キーで開閉）。LCD は k=1、HDMI は k 倍で中央に描く。"""
    w, h = 320 * k, 170 * k
    W, H = out_size or (w, h)
    ox, oy = (W - w) // 2, (H - h) // 2
    img = Image.new("RGB", (W, H), COL_BG)
    d = ImageDraw.Draw(img)
    if k == 1:
        d.fontmode = "1"                                  # LCD は AA 無し
    f, fs = _font(11 * k), _font(9 * k)

    def P(x, y):
        return ox + x * k, oy + y * k

    d.text(P(6, 3), "KEYS", fill=COL_ACCENT, font=f)
    d.text(P(236, 4), "H/Esc: close", fill=COL_LABEL, font=fs)
    y = 19
    for key, desc, layer in KEY_HELP:
        d.text(P(6, y), key, fill=(255, 215, 120), font=fs)
        d.text(P(52, y), desc, fill=COL_TEXT, font=fs)
        t, c = _onoff(show, layer)
        if t:
            d.text(P(196, y), t, fill=c, font=fs)
        y += 11
    d.line([*P(222, 19), *P(222, 164)], fill=(60, 66, 70), width=max(1, k // 2))
    d.text(P(228, 19), "DATA", fill=COL_ACCENT, font=fs)
    yy = 33
    for name, lic in CREDITS:                             # 狭いので 2 行に分ける
        d.text(P(228, yy), name, fill=COL_TEXT, font=fs)
        d.text(P(228, yy + 10), lic, fill=COL_LABEL, font=fs)
        yy += 25
    return img


def render_scene_scaled(scene: dict, k: int, out_size=None) -> Image.Image:
    """LCD 用 Scene（リスト・拡大表示）を k 倍の座標で描き直す（HDMI 出力用）。

    画像を拡大するのではなく座標・文字・点を k 倍して描くので、大画面でも文字が粗くならない。
    情報パネル（MAP モードの右側）は描かない。out_size を渡すとその大きさの中央に置く。
    """
    w, h = scene.get("w", 320) * k, scene.get("h", 170) * k
    W, H = out_size or (w, h)
    ox, oy = (W - w) // 2, (H - h) // 2
    img = Image.new("RGB", (W, H), COL_BG)
    d = ImageDraw.Draw(img)
    font = _font(9 * k)

    def P(x, y):
        return ox + x * k, oy + y * k

    for x, y, rw, rh, r, g, b in scene.get("rects", []):
        x0, y0 = P(x, y)
        d.rectangle([x0, y0, x0 + rw * k - 1, y0 + rh * k - 1], fill=(r, g, b))
    ch = scene.get("chrome", {})
    if ch.get("circle") and ch["circle"][2] > 0:
        cx, cy = P(ch["circle"][0], ch["circle"][1])
        r = ch["circle"][2] * k
        cc = tuple(ch.get("circle_color", [60, 66, 70]))
        d.ellipse([cx - r, cy - r, cx + r, cy + r], outline=cc, width=max(1, k // 2))
        if ch.get("cross", True):
            d.line([cx - r, cy, cx + r, cy], fill=cc)
            d.line([cx, cy - r, cx, cy + r], fill=cc)
        dc = tuple(ch.get("dir_color", [255, 165, 0]))
        for x, y, t in ch.get("dirs", []):
            d.text(P(x, y), t, fill=dc, font=font)
    lc = tuple(scene.get("line_color", [40, 90, 110]))
    for x1, y1, x2, y2 in scene.get("lines", []):
        d.line([*P(x1, y1), *P(x2, y2)], fill=lc, width=max(1, k // 2))
    for x, y, side, r, g, b in scene.get("dso", []):
        cx, cy = P(x, y)
        rr = side * k / 2
        d.ellipse([cx - rr, cy - rr, cx + rr, cy + rr], outline=(r, g, b))
    cnc = tuple(scene.get("cname_color", [120, 130, 110]))
    for x, y, text in scene.get("cnames", []):
        d.text(P(x, y), text, fill=cnc, font=font)
    for x, y, side, r, g, b in scene.get("points", []):
        cx, cy = P(x, y)
        rr = max(1.0, side * k / 2.5)
        d.ellipse([cx - rr, cy - rr, cx + rr, cy + rr], fill=(r, g, b))
    for x, y, r, g, b in scene.get("crosses", []):
        cx, cy = P(x, y)
        d.line([cx - 2 * k, cy, cx + 2 * k, cy], fill=(r, g, b), width=max(1, k // 3))
        d.line([cx, cy - 2 * k, cx, cy + 2 * k], fill=(r, g, b), width=max(1, k // 3))
    for x, y, t, r, g, b in scene.get("labels", []):
        d.text(P(x, y), t, fill=(r, g, b), font=font)
    return img


def render_frame(msg: dict, size=None) -> Image.Image:
    """HDMI へ送るメッセージを描く。

    - `kind: "hdmi"` … 詳細な全天図（`render_hdmi`）
    - `kind: "lcd"`  … リスト・拡大表示の LCD 用 Scene を大きく描く（`render_scene_scaled`）
    - `kind: "help"` … キー一覧と出典（`render_help`）
    """
    if msg.get("kind") == "help":
        W, H = size or (1920, 1080)
        return render_help(msg.get("show"), max(1, min(W // 320, H // 170)), (W, H))
    if msg.get("kind") == "lcd":
        sc = msg["scene"]
        W, H = size or (1920, 1080)
        k = max(1, min(W // sc.get("w", 320), H // sc.get("h", 170)))
        return render_scene_scaled(sc, k, (W, H))
    return render_hdmi(msg)


@functools.lru_cache(maxsize=16)
def _font(size: int):
    for name in ("consola.ttf", "DejaVuSansMono.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default()


def _dot(d, x, y, r, col):
    """半径 r の点。小さい点は四角のほうが潰れずに見える。"""
    if r <= 1.0:
        d.rectangle([x, y, x + 1, y + 1], fill=col)
    elif r <= 1.6:
        d.rectangle([x - 1, y - 1, x + 1, y + 1], fill=col)
    else:
        d.ellipse([x - r, y - r, x + r, y + r], fill=col)


def render_hdmi(scene: dict) -> Image.Image:
    """`kind: "hdmi"` の Scene（`shared/star_catalog/scene_hdmi.py`）を描く。"""
    w, h = scene.get("w", 1920), scene.get("h", 1080)
    img = Image.new("RGB", (w, h), COL_BG)
    d = ImageDraw.Draw(img)
    fs = scene.get("fonts", {})
    f = {k: _font(v) for k, v in fs.items()}

    cx, cy, r = scene["circle"]
    rc = tuple(scene.get("ring_color", [28, 34, 40]))
    for rr in scene.get("alt_rings", []):
        d.ellipse([cx - rr, cy - rr, cx + rr, cy + rr], outline=rc)
    d.line([cx - r, cy, cx + r, cy], fill=rc)
    d.line([cx, cy - r, cx, cy + r], fill=rc)
    d.ellipse([cx - r, cy - r, cx + r, cy + r], outline=tuple(scene.get("circle_color")), width=2)

    lc = tuple(scene.get("line_color", [40, 96, 120]))
    for x1, y1, x2, y2 in scene.get("lines", []):
        d.line([x1, y1, x2, y2], fill=lc, width=2)
    for x, y, rr, cr, cg, cb in scene.get("dso", []):
        d.ellipse([x - rr, y - rr, x + rr, y + rr], outline=(cr, cg, cb))
    cnc = tuple(scene.get("cname_color", [130, 140, 110]))
    for x, y, t in scene.get("cnames", []):
        d.text((x, y), t, fill=cnc, font=f.get("md"))
    for x, y, rr, cr, cg, cb in scene.get("stars", []):
        _dot(d, x, y, rr, (cr, cg, cb))
    for x, y, rr, cr, cg, cb in scene.get("bodies", []):
        _dot(d, x, y, rr, (cr, cg, cb))
    for x, y, t, size, cr, cg, cb in scene.get("labels", []):
        d.text((x, y), t, fill=(cr, cg, cb), font=f.get(size))
    dc = tuple(scene.get("dir_color", [255, 165, 0]))
    for x, y, t in scene.get("dirs", []):
        d.text((x, y), t, fill=dc, font=f.get("xl"))

    # 情報パネル
    meta = scene.get("meta", {})
    px = scene.get("panel_x", h + 40)
    lh = fs.get("lg", 22) + 10
    y = round(h * 0.05)
    d.text((px, y), "STELLAR MAP", fill=COL_ACCENT, font=f.get("title"))
    y += fs.get("title", 44) + 24
    d.text((px, y), meta.get("time_local", ""), fill=COL_TEXT, font=f.get("xl"))
    y += fs.get("xl", 30) + 12
    d.text((px, y), f"lat {meta.get('lat', 0):+.2f}   lon {meta.get('lon', 0):+.2f}",
           fill=COL_TEXT, font=f.get("lg"))
    y += lh
    gtxt, gcol = _gnss_line(meta.get("gnss"))
    d.text((px, y), gtxt, fill=gcol, font=f.get("lg"))
    y += lh + 16
    d.line([px, y, w - 40, y], fill=(60, 66, 70))
    y += 20

    mo = meta.get("moon")
    if mo:
        state = "waxing" if mo.get("waxing") else "waning"
        pos = f"alt {mo['alt']:+.0f}  az {mo['az']:.0f}" if mo.get("alt") is not None else ""
        d.text((px, y), f"Moon {mo.get('frac', 0) * 100:3.0f}% {state:<7} {pos}",
               fill=(225, 225, 205), font=f.get("lg"))
        y += lh
    for p in meta.get("planets", []):
        up = p["alt"] >= 0
        col = (255, 215, 120) if up else (110, 110, 110)
        d.text((px, y), f"{p['name']:<8} alt {p['alt']:+5.0f}  az {p['az']:5.0f}  mag {p['mag']:+.1f}",
               fill=col, font=f.get("lg"))
        y += lh
    y += 16
    d.line([px, y, w - 40, y], fill=(60, 66, 70))
    y += 20
    c = meta.get("counts", {})
    d.text((px, y), f"stars {c.get('stars', 0)} (mag <= {meta.get('mag_view', 0):.1f})",
           fill=(0, 200, 80), font=f.get("lg"))
    y += lh
    d.text((px, y), f"constellations {c.get('constellations', 0)}   DSO {c.get('dso', 0)}",
           fill=COL_LABEL, font=f.get("lg"))
    y += lh
    vh = meta.get("view_heading", 180.0)
    face = {0: "N", 90: "E", 180: "S", 270: "W"}.get(round(vh) % 360, f"{vh:.0f}")
    d.text((px, y), f"view: facing {face}, looking up", fill=COL_LABEL, font=f.get("lg"))
    y += lh + 16
    d.line([px, y, w - 40, y], fill=(60, 66, 70))
    y += 20

    # 操作キー（1 列・ON/OFF は右端の列に揃える）。UI が scene["ui"]["show"] に
    # レイヤの ON/OFF を入れて送る。
    show = scene.get("ui", {}).get("show")
    d.text((px, y), "KEYS (on CardputerZero)", fill=COL_ACCENT, font=f.get("lg"))
    y += lh
    fm = f.get("md")
    kh = fs.get("md", 18) + 8
    kx = px + round(110 * h / 1080)                       # 説明文の開始位置
    sx = kx + max(d.textlength(desc, font=fm) for _k, desc, _l in KEY_HELP) + 24
    for i, (key, desc, layer) in enumerate(KEY_HELP):
        cy0 = y + i * kh
        d.text((px, cy0), key, fill=(255, 215, 120), font=fm)
        d.text((kx, cy0), desc, fill=COL_TEXT, font=fm)
        t, c = _onoff(show, layer)
        if t:
            d.text((sx, cy0), t, fill=c, font=fm)

    d.text((px, h - round(h * 0.05) - fs.get("sm", 15)),
           "HYG (CC BY-SA 4.0) / OpenNGC (CC BY-SA 4.0) / Stellarium lines (MIT)",
           fill=COL_LABEL, font=f.get("sm"))
    return img


_STATUS_HINT = {
    "MAP": "H: keys   Enter: list   Tab: planets   Q: quit",
    "LIST": "on HDMI  F/X: move  Enter: zoom  Esc: back",
    "PLIST": "on HDMI  F/X: move  Enter: zoom  Esc: back",
    "ZOOM": "on HDMI  F/X: zoom in/out  Esc: back",
    "PZOOM": "on HDMI  F/X: zoom in/out  Esc: back",
    "HELP": "keys on HDMI   H / Esc: close",
}


def render_status(scene: dict, hdmi_size=None, mode: str = "MAP") -> Image.Image:
    """HDMI 出力中の LCD 用の簡易ステータス（日時・観測地・方位・GNSS）。

    `scene` は LCD 用 Scene（MAP モード）。meta だけを使う。`mode` が MAP 以外（リスト・拡大を
    HDMI に出している）のときは最下段の操作案内をそのモード用にする。
    """
    w, h = 320, 170
    img = Image.new("RGB", (w, h), COL_BG)
    d = ImageDraw.Draw(img)
    d.fontmode = "1"
    big, mid, sm = _font(22), _font(15), _font(11)
    meta = scene.get("meta", {})
    d.text((8, 4), "STELLAR MAP", fill=COL_ACCENT, font=mid)
    out = f"HDMI {hdmi_size[0]}x{hdmi_size[1]}" if hdmi_size else "HDMI"
    d.text((w - 8 - int(len(out) * 6.6), 7), out, fill=(0, 200, 80), font=sm)
    d.line([8, 24, w - 8, 24], fill=(60, 66, 70))
    d.text((8, 30), meta.get("time_local", ""), fill=COL_TEXT, font=big)
    d.text((8, 60), f"lat {meta.get('lat', 0):+.2f}  lon {meta.get('lon', 0):+.2f}",
           fill=COL_TEXT, font=mid)
    d.text((8, 82), *_gnss_line(meta.get("gnss")), font=mid)
    hd = meta.get("heading", 0.0) % 360.0
    card = "N NE E SE S SW W NW".split()[int((hd + 22.5) // 45) % 8]
    d.text((8, 106), f"heading {hd:5.1f}  {card}", fill=COL_ACCENT, font=mid)
    mo = meta.get("moon")
    c = meta.get("counts", {})
    tail = f"planets up {c.get('planets', 0)}"
    if mo:
        tail = f"Moon {mo.get('frac', 0) * 100:.0f}%  " + tail
    d.text((8, 128), tail, fill=(255, 215, 120), font=mid)
    hint = _STATUS_HINT.get(mode, _STATUS_HINT["MAP"])
    d.text((8, 152), hint, fill=COL_LABEL if mode == "MAP" else (255, 165, 0), font=sm)
    return img


def main() -> None:
    here = Path(__file__).resolve().parent
    ap = argparse.ArgumentParser(description="Scene JSON → PNG (プロトコル検証)")
    ap.add_argument("--in", dest="inp", default=None, help="Scene JSON パス（既定は stdin）")
    ap.add_argument("--out", default=str(here.parent / "poc" / "out" / "scene.png"))
    ap.add_argument("--scale", type=int, default=4)
    ap.add_argument("--hdmi", action="store_true",
                    help="HDMI 用 Scene（kind=hdmi・サイドカーの --hdmi で出る）を描く")
    ap.add_argument("--status", action="store_true",
                    help="HDMI 出力中の LCD 簡易ステータスを描く")
    ap.add_argument("--keys", action="store_true", help="LCD のキー一覧（H キーの画面）を描く")
    args = ap.parse_args()

    if args.keys:
        img = render_help({"lines": True, "dso": True, "labels": True, "cnames": False})
        _save(img, Path(args.out), args.scale)
        return
    raw = Path(args.inp).read_text(encoding="utf-8") if args.inp else sys.stdin.read()
    rows = [json.loads(s) for s in raw.strip().splitlines() if s.strip()]
    hd = [r for r in rows if r.get("kind") == "hdmi"]
    lcd = [r for r in rows if r.get("kind") != "hdmi"]
    if args.hdmi:
        if not hd:
            raise SystemExit("HDMI 用 Scene が無い（サイドカーに --hdmi 1920x1080 を付ける）")
        img = render_hdmi(hd[-1])
        args.scale = 1
    elif args.status:
        img = render_status(lcd[-1], (1920, 1080))
    else:
        img = render_scene(lcd[-1])                     # JSON Lines の最新行
    _save(img, Path(args.out), args.scale)


def _save(img, out: Path, scale: int) -> None:
    out.parent.mkdir(parents=True, exist_ok=True)
    img.save(out)
    print(f"[ok] saved {out}")
    if scale > 1:
        big = img.resize((img.width * scale, img.height * scale), Image.NEAREST)
        bp = out.with_name(out.stem + f"_{scale}x" + out.suffix)
        big.save(bp)
        print(f"[ok] saved {bp}")


if __name__ == "__main__":
    main()
