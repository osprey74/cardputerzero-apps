#!/usr/bin/env python3
"""App15 NCIR 温度計（CardputerZero・320×170 フレームバッファ UI）。

M5Stack NCIR ユニット（MLX90614）で物体の表面温度を非接触で測る。医療用ではない。

センサーは CoreS3 の Port A につなぎ、CoreS3 フロントエンド（firmware/cores3-frontend）が USB CDC で
送る JSON の ncir を受ける（HANDOFF §App15 の第一推奨）。CoreS3 は本体の USB-A に挿す（USB Switch は Host）。

画面: 1=測定 / 2=グラフ / 3=比較 / 4=プリセット（Z/C・Tab で切替）
キー: Enter 値の保持（測定）・適用（プリセット）/ Space 測定点を記録 / R Min・Max・平均をリセット /
      U ℃⇔℉ / A 平滑化（1・4・8・16）/ L CSV 記録の開始・停止 / F/X プリセット（測定）・範囲（グラフ）・
      選択（比較・プリセット）/ E カスタムの閾値を編集 / Backspace 最後の測定点を消す /
      Esc 測定へ / S 画面保存 / Q 終了

使い方:
  python3 ncir_thermometer.py                    # 実機（ランチャーから起動）
  python3 ncir_thermometer.py --demo --headless --script "20 shot /tmp/a.png; 21 quit"
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time

from PIL import Image, ImageDraw

_HERE = os.path.dirname(os.path.abspath(__file__))
for p in (os.path.join(_HERE, "..", "..", "..", "shared"), os.path.join(_HERE, "..", "shared")):
    if os.path.isdir(p):
        sys.path.insert(0, os.path.abspath(p))
sys.path.insert(0, _HERE)

from fb_ui import KEY, THEME, common_args, font, footer, new_canvas, run, text_w, truncate  # noqa: E402
from mlx90614 import CoreS3Source, DemoSource  # noqa: E402
from thermo import (LEVELS, Checkpoints, CsvLog, Preset, Smoother, Stats, Trend, classify,  # noqa: E402
                    fmt_temp, presets_from_config, ratio)

VERSION = "0.2.0"
VIEWS = ["MEASURE", "GRAPH", "COMPARE", "PRESET"]
VIEW_TITLE = {"MEASURE": "測定", "GRAPH": "グラフ", "COMPARE": "比較", "PRESET": "プリセット"}
CONFIG = os.path.expanduser("~/.config/cardputerzero/ncir_thermometer.json")
BODY_TOP, BODY_BOTTOM = 17, 156
STALE_SEC = 3.0
LEVEL_COLOR = {"normal": THEME["good"], "ok": THEME["good"], "warn": THEME["warn"], "alert": THEME["bad"],
               "high": THEME["bad"], "low": THEME["accent"], "none": THEME["dim"]}
NOTICE = "医療用ではありません（物体の表面温度を測る道具です）"


def load_config() -> dict:
    try:
        with open(CONFIG, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save_config(cfg: dict) -> None:
    try:
        os.makedirs(os.path.dirname(CONFIG), exist_ok=True)
        with open(CONFIG, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=1)
    except OSError:
        pass


class ThermoApp:
    def __init__(self, cfg: dict, demo: bool, log_dir: str, port: str | None):
        self.cfg = cfg
        self.demo = demo
        self.port = port
        self.src = None
        self.presets = presets_from_config(cfg)
        self.pi = min(max(int(cfg.get("preset", 0)), 0), len(self.presets) - 1)
        self.unit = "F" if cfg.get("unit") == "F" else "C"
        self.sm = Smoother(int(cfg.get("smooth", 4)))
        self.stats = Stats()
        self.trend = Trend()
        self.points = Checkpoints()
        self.log = CsvLog(log_dir)
        self.view = "MEASURE"
        self.range_i = 0
        self.sel = 0
        self.edit = None                    # カスタム編集中: "warn" | "alert"
        self.hold = None                    # 保持中の (t_obj, t_amb)
        self.cur = None                     # 平滑化後の t_obj
        self.amb = None
        self.last_ts = 0.0
        self.level = "none"
        self.hits = 0                       # 注意域から超過・高いへ入った回数
        self.msg, self.msg_until = NOTICE, time.time() + 5
        self.last_draw = 0.0

    # ---- 読み取り元 ----
    @property
    def preset(self) -> Preset:
        return self.presets[self.pi]

    def start_source(self) -> None:
        self.stop_source()
        self.src = DemoSource().start() if self.demo else CoreS3Source(port=self.port).start()

    def stop_source(self) -> None:
        if self.src is not None:
            self.src.close()
            self.src = None

    def flash(self, text: str, sec: float = 2.5) -> None:
        self.msg, self.msg_until = text, time.time() + sec

    def save(self) -> None:
        if self.demo:                       # デモでは設定ファイルに触れない
            return
        self.cfg.update({"preset": self.pi, "unit": self.unit, "smooth": self.sm.n})
        c = next(p for p in self.presets if p.group == "カスタム")
        self.cfg["custom"] = {"warn": c.warn, "alert": c.alert}
        save_config(self.cfg)

    # ---- 測定値 ----
    def ingest(self) -> bool:
        if self.src is None:
            return False
        got = self.src.drain()
        for ts, obj, amb in got:
            v = self.sm.add(obj)
            self.cur, self.amb, self.last_ts = v, amb, ts
            self.stats.add(v)
            lv = classify(self.preset, v)
            if lv in ("alert", "high") and self.level not in ("alert", "high"):
                self.hits += 1
            self.level = lv
            sec = self.trend.add(ts, obj)
            if sec and self.log.active:
                self.log.write(sec[0], sec[1], amb, self.preset.name, classify(self.preset, sec[1]))
        return bool(got)

    def fresh(self) -> bool:
        return self.cur is not None and time.time() - self.last_ts < STALE_SEC

    # ---- キー ----
    def on_key(self, code: int, repeat: bool):
        if self.edit:
            return self.key_edit(code, repeat)
        if code in (KEY["up"], KEY["down"]):
            step = -1 if code == KEY["up"] else 1
            if self.view == "MEASURE" and not repeat:
                self.set_preset(self.pi + step)
            elif self.view == "GRAPH" and not repeat:
                self.range_i = (self.range_i + step) % len(Trend.RANGES)
            elif self.view == "COMPARE" and self.points.items:
                self.sel = (self.sel + step) % len(self.points.items)
            elif self.view == "PRESET":
                self.sel = (self.sel + step) % len(self.presets)
            return True
        if repeat:
            return False
        if code in (KEY["tab"], KEY["right"]):
            self.goto(VIEWS[(VIEWS.index(self.view) + 1) % len(VIEWS)])
        elif code == KEY["left"]:
            self.goto(VIEWS[(VIEWS.index(self.view) - 1) % len(VIEWS)])
        elif code in (KEY["1"], KEY["2"], KEY["3"], KEY["4"]):
            self.goto(VIEWS[[KEY["1"], KEY["2"], KEY["3"], KEY["4"]].index(code)])
        elif code == KEY["esc"]:
            self.goto("MEASURE")
        elif code == KEY["enter"]:
            if self.view == "PRESET":
                self.set_preset(self.sel)
                self.goto("MEASURE")
            elif self.hold is not None:
                self.hold = None
                self.flash("保持を解除")
            elif self.cur is not None:
                self.hold = (self.cur, self.amb)
                self.flash("値を保持中（Enter で解除）", 3)
        elif code == KEY["space"]:
            if not self.fresh():
                self.flash("測定値がありません")
            else:
                p, dropped = self.points.add(time.time(), self.cur, self.amb)
                self.sel = len(self.points.items) - 1
                self.flash(f"測定点 {p.no} を記録 {fmt_temp(p.t_obj, self.unit)}{self.u()}"
                           + ("（最も古い点を消去）" if dropped else ""))
        elif code == KEY["backspace"]:
            p = self.points.remove_last()
            self.sel = max(0, min(self.sel, len(self.points.items) - 1))
            self.flash(f"測定点 {p.no} を消去" if p else "測定点はありません")
        elif code == KEY["r"]:
            self.stats.reset()
            self.hits = 0
            self.flash("Min / Max / 平均をリセット")
        elif code == KEY["u"]:
            self.unit = "F" if self.unit == "C" else "C"
            self.save()
        elif code == KEY["a"]:
            n = self.sm.cycle()
            self.save()
            self.flash(f"平滑化: {n} サンプルの移動平均" if n > 1 else "平滑化: なし")
        elif code == KEY["l"]:
            if self.log.active:
                path = self.log.stop()
                self.flash(f"記録を保存: {os.path.basename(path)}（{self.log.rows} 行）", 4)
            else:
                path = self.log.start()
                self.flash("CSV 記録を開始: " + os.path.basename(path), 3)
        elif code == KEY["e"] and self.view == "PRESET":
            if self.presets[self.sel].group == "カスタム":
                self.edit = "warn"
            else:
                self.flash("閾値を変えられるのはカスタムだけです")
        else:
            return False
        return True

    def key_edit(self, code: int, repeat: bool):
        c = self.presets[self.sel]
        if code in (KEY["up"], KEY["down"], KEY["right"], KEY["left"]):
            step = {KEY["up"]: 1, KEY["down"]: -1, KEY["right"]: 10, KEY["left"]: -10}[code]
            if self.edit == "warn":
                c.warn = max(-70.0, min(c.alert - 1, c.warn + step))
            else:
                c.alert = min(380.0, max(c.warn + 1, c.alert + step))
            return True
        if repeat:
            return False
        if code == KEY["tab"]:
            self.edit = "alert" if self.edit == "warn" else "warn"
        elif code in (KEY["enter"], KEY["esc"]):
            self.edit = None
            self.save()
            self.flash("カスタムの閾値を保存: " + c.summary(self.unit))
        else:
            return False
        return True

    def goto(self, view: str) -> None:
        self.view = view
        if view == "PRESET":
            self.sel = self.pi
        elif view == "COMPARE":
            self.sel = max(0, len(self.points.items) - 1)

    def set_preset(self, i: int) -> None:
        self.pi = i % len(self.presets)
        self.level = classify(self.preset, self.cur)
        self.save()
        self.flash(f"プリセット: {self.preset.name}（{self.preset.summary(self.unit)}）", 3)

    def tick(self) -> bool:
        changed = self.ingest()
        now = time.time()
        if changed or now - self.last_draw >= 0.5:
            self.last_draw = now
            return True
        return False

    def close(self) -> None:
        path = self.log.stop()
        if path:
            print(f"saved {path}", file=sys.stderr)
        self.stop_source()

    # ---- 描画 ----
    def u(self) -> str:
        return "℉" if self.unit == "F" else "℃"

    def render(self) -> Image.Image:
        img, d = new_canvas()
        self.draw_header(d)
        if self.view == "MEASURE":
            self.draw_measure(d)
        elif self.view == "GRAPH":
            self.draw_graph(d)
        elif self.view == "COMPARE":
            self.draw_compare(d)
        else:
            self.draw_preset(d)
        if time.time() < self.msg_until:
            hint = self.msg
        elif self.edit:
            hint = "F/X ±1  Z/C ±10  Tab 注意⇔超過  Enter 保存"
        else:
            hint = {"MEASURE": "F/X プリセット Enter 保持 Space 点 R 初期化 L 記録 U ℃℉ A 平滑",
                    "GRAPH": "F/X 範囲  Z/C 画面  L 記録  Space 測定点",
                    "COMPARE": "Space 記録  BS 最後を消す  F/X 選択  Z/C 画面",
                    "PRESET": "F/X 選択  Enter 適用  E カスタム編集  Esc 戻る"}[self.view]
        footer(d, hint)
        return img

    def draw_header(self, d: ImageDraw.ImageDraw) -> None:
        d.rectangle((0, 0, 320, 15), fill=THEME["panel"])
        fb, fs, fm = font(12, "bold"), font(11), font(11, "mono")
        d.text((4, 1), "NCIR", font=fb, fill=THEME["accent"])
        d.text((42, 1), VIEW_TITLE[self.view], font=fs, fill=THEME["fg"])
        x = 42 + text_w(fs, VIEW_TITLE[self.view]) + 8
        if self.log.active:
            blink = int(time.time()) % 2 == 0
            d.ellipse((x, 4, x + 8, 12), fill=THEME["bad"] if blink else THEME["panel"])
            d.text((x + 11, 2), f"REC {self.log.rows}", font=fm, fill=THEME["bad"])
        src = self.src.title if self.src else "—"
        st = self.src.status()["state"] if self.src else "off"
        col = THEME["good"] if st == "ok" and self.fresh() else THEME["warn"] if st in ("wait", "error") \
            else THEME["bad"]
        clock = time.strftime("%H:%M")
        cx = 316 - text_w(fm, clock)
        d.text((cx, 2), clock, font=fm, fill=THEME["dim"])
        rx = cx - 8 - text_w(fs, src)
        d.text((rx, 1), src, font=fs, fill=THEME["dim"])
        d.ellipse((rx - 10, 5, rx - 4, 11), fill=col)

    def draw_status_msg(self, d: ImageDraw.ImageDraw) -> bool:
        """測定値が無いときの案内。描いたら True。"""
        if self.fresh() or self.hold is not None:
            return False
        if self.src is None:
            title, col, sub = "読み取りを止めています", THEME["dim"], ""
        else:
            s = self.src.status()
            if s["state"] == "nodata":
                title, col = "センサーが見つかりません", THEME["bad"]
            elif s["state"] == "error":
                title, col = "読み取りに失敗しています", THEME["warn"]
            else:
                title, col = "接続を待っています…", THEME["fg"]
            sub = s["error"] or s["detail"] or ""
        d.text((8, BODY_TOP + 8), title, font=font(16, "bold"), fill=col)
        d.text((8, BODY_TOP + 34), truncate(font(10), sub, 304), font=font(10), fill=THEME["dim"])
        d.text((8, BODY_TOP + 58), "NCIR は CoreS3 の Port A に挿し、CoreS3 を本体の USB-A へ", font=font(11),
               fill=THEME["fg"])
        d.text((8, BODY_TOP + 76), "（本体左の USB Switch は Host 側）", font=font(11), fill=THEME["dim"])
        return True

    def draw_measure(self, d: ImageDraw.ImageDraw) -> None:
        if self.draw_status_msg(d):
            return
        obj, amb = self.hold if self.hold is not None else (self.cur, self.amb)
        lv = classify(self.preset, obj)
        col = LEVEL_COLOR[lv] if self.fresh() or self.hold is not None else THEME["dim"]
        # 判定の帯と数値
        d.rectangle((0, BODY_TOP, 4, BODY_TOP + 82), fill=col)
        fb = font(50, "bold")
        t = fmt_temp(obj, self.unit)
        d.text((12, BODY_TOP - 6), t, font=fb, fill=col)
        d.text((14 + text_w(fb, t), BODY_TOP + 6), self.u(), font=font(20, "bold"), fill=col)
        fs = font(12, "bold")
        badge = LEVELS[lv]
        bw = text_w(fs, badge) + 10
        d.rounded_rectangle((12, BODY_TOP + 60, 12 + bw, BODY_TOP + 77), radius=3, fill=col)
        d.text((17, BODY_TOP + 61), badge, font=fs, fill=THEME["bg"])
        d.text((20 + bw, BODY_TOP + 62), truncate(font(11), self.preset.name, 190 - bw - 20),
               font=font(11), fill=THEME["fg"])
        if self.hold is not None:
            d.rounded_rectangle((150, BODY_TOP + 60, 196, BODY_TOP + 77), radius=3, outline=THEME["accent"])
            d.text((156, BODY_TOP + 61), "HOLD", font=font(11, "bold"), fill=THEME["accent"])
        # 右の列: 環境・統計
        x0 = 206
        d.line((x0 - 6, BODY_TOP + 2, x0 - 6, BODY_TOP + 84), fill=THEME["line"])
        fl, fv = font(11), font(13, "bold")
        st = self.stats
        rows = [("環境", fmt_temp(amb, self.unit)), ("Max", fmt_temp(st.max, self.unit)),
                ("Min", fmt_temp(st.min, self.unit)), ("平均", fmt_temp(st.avg, self.unit)),
                ("超過", f"{self.hits} 回")]
        y = BODY_TOP
        for k, v in rows:
            d.text((x0, y + 2), k, font=fl, fill=THEME["dim"])
            d.text((316 - text_w(fv, v), y), v, font=fv, fill=THEME["fg"])
            y += 17
        # 下: 閾値のバー（全幅）と、プリセットの値・注意書き
        y = BODY_TOP + 94
        p = self.preset
        x1, x2 = 12, 316
        d.rectangle((x1, y, x2, y + 8), outline=THEME["line"])
        if p.kind == "target":
            a, b = ratio(p, p.target - p.tol), ratio(p, p.target + p.tol)
            d.rectangle((x1 + (x2 - x1) * a, y + 1, x1 + (x2 - x1) * b, y + 7), fill=(30, 70, 40))
        else:
            a = ratio(p, p.warn)
            d.rectangle((x1 + (x2 - x1) * a, y + 1, x2 - 1, y + 7), fill=(70, 60, 20))
        r = ratio(p, obj)
        mx = x1 + (x2 - x1) * r
        d.rectangle((mx - 2, y - 2, mx + 2, y + 10), fill=col)
        f10 = font(10)
        info = f"{p.summary(self.unit)}   平滑 {self.sm.n}" + ("" if self.fresh() else "   ※更新なし")
        d.text((12, y + 13), info, font=f10, fill=THEME["dim"])
        d.text((316 - text_w(f10, "※医療用ではありません"), y + 30), "※医療用ではありません",
               font=f10, fill=THEME["dim"])

    def draw_graph(self, d: ImageDraw.ImageDraw) -> None:
        span, label = Trend.RANGES[self.range_i]
        now = time.time()
        pts = self.trend.window(span, now)
        x0, y0, x1, y1 = 34, BODY_TOP + 16, 314, BODY_BOTTOM - 4
        cur = fmt_temp(self.cur, self.unit) + self.u() if self.fresh() else "—"
        d.text((4, BODY_TOP), f"直近 {label}", font=font(11, "bold"), fill=THEME["accent"])
        d.text((316 - text_w(font(11, "bold"), cur), BODY_TOP), cur, font=font(11, "bold"),
               fill=LEVEL_COLOR[classify(self.preset, self.cur)] if self.fresh() else THEME["dim"])
        d.rectangle((x0, y0, x1, y1), outline=THEME["line"])
        p = self.preset
        refs = [p.target - p.tol, p.target + p.tol] if p.kind == "target" else [p.warn, p.alert]
        vals = [v for _, v in pts]
        lo = min(vals + refs[:1]) if vals else refs[0] - 10
        hi = max(vals + refs[-1:]) if vals else refs[-1] + 10
        if vals:                                      # 閾値が遠すぎるときは値の範囲に寄せる
            lo, hi = min(vals), max(vals)
            for r in refs:
                if lo - 30 <= r <= hi + 30:
                    lo, hi = min(lo, r), max(hi, r)
        pad = max(2.0, (hi - lo) * 0.1)
        lo, hi = lo - pad, hi + pad

        def ty(v: float) -> float:
            return y1 - (v - lo) / (hi - lo) * (y1 - y0)
        fm = font(9, "mono")
        digits = 0 if hi - lo >= 10 else 1
        for v in (lo, (lo + hi) / 2, hi):
            y = min(max(ty(v) - 6, y0 - 2), y1 - 10)
            d.text((2, y), fmt_temp(v, self.unit, digits).rjust(5), font=fm, fill=THEME["dim"])
            d.line((x0 - 3, ty(v), x0, ty(v)), fill=THEME["line"])
        for r, c in zip(refs, ([THEME["good"]] * 2) if p.kind == "target" else [THEME["warn"], THEME["bad"]]):
            if lo < r < hi:
                y = ty(r)
                for x in range(x0 + 1, x1, 6):
                    d.line((x, y, min(x + 3, x1 - 1), y), fill=c)
        if len(pts) > 1:
            line = [(x1 - (now - s) / span * (x1 - x0), ty(v)) for s, v in pts]
            d.line(line, fill=THEME["accent"], width=2)
        elif not pts:
            d.text((x0 + 60, (y0 + y1) / 2 - 8), "測定値がたまるとここに描きます", font=font(11), fill=THEME["dim"])
        if vals:
            s = f"max {fmt_temp(max(vals), self.unit)}  min {fmt_temp(min(vals), self.unit)}"
            d.text((x0 + 4, y0 + 2), s, font=fm, fill=THEME["dim"])

    def draw_compare(self, d: ImageDraw.ImageDraw) -> None:
        items = self.points.items
        if not items:
            d.text((8, BODY_TOP + 10), "測定点はまだありません", font=font(14, "bold"), fill=THEME["fg"])
            d.text((8, BODY_TOP + 36), "Space で今の値を記録します（最大 8 点）。", font=font(11), fill=THEME["dim"])
            d.text((8, BODY_TOP + 54), "部品や場所を順に測り、1 点目との差を比べられます。", font=font(11),
                   fill=THEME["dim"])
            return
        fm, fh = font(12, "mono"), font(10)
        y = BODY_TOP + 1
        for x, h in ((6, "No"), (34, "時刻"), (110, "物体"), (186, "1点目との差"), (266, "環境")):
            d.text((x, y), h, font=fh, fill=THEME["dim"])
        y += 14
        base = items[0].t_obj
        hi = max(p.t_obj for p in items)
        for i, p in enumerate(items):
            if i == self.sel:
                d.rectangle((0, y - 1, 320, y + 14), fill=THEME["sel"])
            col = THEME["bad"] if p.t_obj == hi and len(items) > 1 else THEME["fg"]
            diff = p.t_obj - base
            dd = diff * 9 / 5 if self.unit == "F" else diff
            d.text((6, y), f"{p.no:>2}", font=fm, fill=THEME["dim"])
            d.text((34, y), time.strftime("%H:%M:%S", time.localtime(p.ts)), font=fm, fill=THEME["fg"])
            d.text((110, y), f"{fmt_temp(p.t_obj, self.unit):>6}", font=fm, fill=col)
            d.text((110 + text_w(fm, "000000") + 1, y), self.u(), font=font(11), fill=col)
            d.text((186, y), "  基準" if i == 0 else f"{dd:+7.1f}", font=fm if i else font(11), fill=THEME["dim"]
                   if i == 0 else (THEME["warn"] if dd > 0 else THEME["accent"]))
            d.text((266, y), f"{fmt_temp(p.t_amb, self.unit):>5}", font=fm, fill=THEME["dim"])
            y += 16

    def draw_preset(self, d: ImageDraw.ImageDraw) -> None:
        y = BODY_TOP + 1
        fs, fm = font(11), font(11)
        for i, p in enumerate(self.presets):
            if i == self.sel:
                d.rectangle((0, y - 1, 320, y + 13), fill=THEME["sel"])
            mark = "●" if i == self.pi else " "
            d.text((4, y), mark, font=fs, fill=THEME["good"])
            d.text((18, y), p.group, font=font(10), fill=THEME["dim"])
            d.text((66, y), p.name, font=fs, fill=THEME["fg"])
            s = p.summary(self.unit)
            col = THEME["fg"]
            if self.edit and i == self.sel:
                w = f"{fmt_temp(p.warn, self.unit, 0)}{self.u()}"
                a = f"{fmt_temp(p.alert, self.unit, 0)}{self.u()}"
                s = f"注意 [{w}] / 超過 {a}" if self.edit == "warn" else f"注意 {w} / 超過 [{a}]"
                col = THEME["warn"]
            d.text((316 - text_w(fm, s), y), s, font=fm, fill=col)
            y += 15


def main() -> None:
    ap = argparse.ArgumentParser(description="App15 NCIR thermometer (CardputerZero)")
    ap.add_argument("--port", default=None, help="CoreS3 のシリアルポート（既定は /dev/ttyACM* を探す）")
    ap.add_argument("--log-dir", default=os.path.expanduser("~/ncir_logs"))
    ap.add_argument("--demo", action="store_true", help="疑似データで動かす（PC での画面確認用）")
    ap.add_argument("--view", choices=VIEWS, default="MEASURE")
    ap.add_argument("--version", action="version", version=VERSION)
    common_args(ap, "ncir")
    args = ap.parse_args()

    cfg = load_config()
    app = ThermoApp(cfg, args.demo, args.log_dir, args.port)
    app.view = args.view
    app.start_source()
    run(app, args)


if __name__ == "__main__":
    main()
