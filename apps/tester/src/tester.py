#!/usr/bin/env python3
"""App13 テスター（CardputerZero・320×170 フレームバッファ UI）。

M5Stack INA226-10A ユニットで DC の電圧・電流・電力を測る。ユニットは CoreS3 の Port A につなぎ、
CoreS3 フロントエンド（firmware/cores3-frontend）が送る JSON の ina を USB か BLE で受ける
（USB がつながっていれば USB、無ければ BLE。--usb／--ble で固定）。DC 30V・±10A まで。AC は測れない。

画面: 1=V/A/W / 2=電圧（3.3・5・12V の判定）/ 3=グラフ（直近 30 秒）/ 4=導通（Z/C・Tab で切替）
キー: Enter 値の保持・導通の確認 / R Min・Max・平均をリセット / L CSV 記録の開始・停止 /
      F/X 電圧のプリセット（電圧）・しきい値（導通）/ Esc V/A/W へ / S 画面保存 / Q 終了
ノブ: 赤 回転=画面 押下=リセット・導通の確認 / 青 回転=プリセット・しきい値 押下=記録

使い方:
  python3 tester.py                    # 実機（ランチャーから起動）
  python3 tester.py --demo --headless --script "15 shot /tmp/a.png; 16 quit"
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
from input_encoder import EncoderAccumulator  # noqa: E402
from meter import (CONT_DEFAULT_MA, CONT_STEP_MA, V_PRESETS, V_TOL, CsvLog, DemoSource, History,  # noqa: E402
                   Sample, Stats, axis_range, clamp_threshold, continuity, fmt_amp, fmt_volt, fmt_watt,
                   joined, judge_voltage)

VERSION = "0.1.0"
VIEWS = ["METER", "VOLT", "GRAPH", "CONT"]
VIEW_TITLE = {"METER": "V/A/W", "VOLT": "電圧", "GRAPH": "グラフ", "CONT": "導通"}
# 画面ごとの結線（HANDOFF §App13「接続パターン」）。グラフはどの結線でも使う
PATTERN = {"METER": 1, "VOLT": 2, "CONT": 3}
PATTERN_TEXT = {1: "結線1 電源と負荷の間に直列（IN→OUT）",
                2: "結線2 OUT＋／OUT− をプローブに",
                3: "結線3 5V→1kΩ→IN＋・OUT をプローブに"}
CONFIG = os.path.expanduser("~/.config/cardputerzero/tester.json")
BODY_TOP, BODY_BOTTOM = 17, 156
STALE_SEC = 3.0
GRAPH_SPAN = 30
TRANSPORT = {"usb": "USB", "ble": "BLE", "demo": "デモ"}
JUDGE = {"ok": ("OK", "good"), "low": ("低い", "bad"), "high": ("高い", "bad"),
         "open": ("入力なし", "dim"), "none": ("—", "dim")}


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


class TesterApp:
    def __init__(self, cfg: dict, src, log_dir: str, persist: bool = True):
        self.cfg = cfg
        self.src = src                       # CoreS3Link か DemoSource（start 済み）
        self.persist = persist               # False ならデモ・テスト（設定ファイルに触れない）
        try:
            self.vi = min(max(int(cfg.get("v_preset", 1)), 0), len(V_PRESETS) - 1)
            self.cont_ma = clamp_threshold(float(cfg.get("cont_ma", CONT_DEFAULT_MA)))
        except (TypeError, ValueError):
            self.vi, self.cont_ma = 1, CONT_DEFAULT_MA
        self.enc = EncoderAccumulator()
        self.st = {"v": Stats(), "i": Stats(), "p": Stats()}
        self.hist = History()
        self.log = CsvLog(log_dir)
        self.view = "METER"
        self.pattern = None                  # 今の結線（最後に案内したもの）
        self.cont_ok = False                 # 導通: 1kΩ の確認を済ませたか
        self.cur: Sample | None = None
        self.hold: Sample | None = None
        self.bat = None
        self.ina_missing = False
        self.msg, self.msg_until = "", 0.0
        self.last_draw = 0.0
        self.announce()

    # ---- 共通 ----
    def flash(self, text: str, sec: float = 2.5) -> None:
        self.msg, self.msg_until = text, time.time() + sec

    def save(self) -> None:
        if not self.persist:
            return
        self.cfg.update({"v_preset": self.vi, "cont_ma": self.cont_ma})
        save_config(self.cfg)

    def fresh(self) -> bool:
        return self.cur is not None and time.time() - self.cur.ts < STALE_SEC

    def shown(self) -> Sample | None:
        return self.hold if self.hold is not None else self.cur

    # ---- 測定値 ----
    def ingest(self) -> bool:
        got = self.src.drain() if self.src is not None else []
        for ts, fr in got:
            self.enc.feed(fr.encoders)
            if fr.bat is not None:
                self.bat = fr.bat
            a = fr.ina
            if a is None or a.v is None or a.i is None:
                self.ina_missing = True
                continue
            self.ina_missing = False
            # 電力は V×I で求める（INA226 の電力レジスタは 8mW 刻みで、小さい負荷では粗い）
            s = Sample(ts, a.v, a.i, a.v * a.i)
            self.cur = s
            self.st["v"].add(s.v)
            self.st["i"].add(s.i)
            self.st["p"].add(s.p)
            self.hist.add(s)
            self.log.write(s)
        return bool(got)

    # ---- 操作 ----
    def goto(self, view: str) -> None:
        if view == self.view:
            return
        self.view = view
        self.cont_ok = False                 # 導通に入るたびに 1kΩ を確かめる
        self.announce()

    def step_view(self, n: int) -> None:
        if n:
            self.goto(VIEWS[(VIEWS.index(self.view) + n) % len(VIEWS)])

    def announce(self) -> None:
        """画面に合う結線を 3 秒知らせる。結線が変わるときはそのことも書く。"""
        pat = PATTERN.get(self.view)
        if pat is None:
            return
        changed = self.pattern is not None and pat != self.pattern
        self.pattern = pat
        self.flash(("結線を変更→ " if changed else "") + PATTERN_TEXT[pat], 3.0)

    def reset_stats(self) -> None:
        for s in self.st.values():
            s.reset()
        self.flash("Min / Max / 平均をリセット")

    def toggle_log(self) -> None:
        if self.log.active:
            path = self.log.stop()
            self.flash(f"記録を保存: {os.path.basename(path)}（{self.log.rows} 行）", 4)
        else:
            try:
                path = self.log.start()
            except OSError as ex:
                self.flash(f"記録を始められません: {ex}", 4)
                return
            self.flash("CSV 記録を開始: " + os.path.basename(path), 3)

    def toggle_hold(self) -> None:
        if self.hold is not None:
            self.hold = None
            self.flash("保持を解除")
        elif self.cur is not None:
            self.hold = self.cur
            self.flash("値を保持中（Enter で解除）", 3)

    def adjust(self, n: int) -> None:
        """電圧: プリセットを切り替える／導通: しきい値を変える。"""
        if not n:
            return
        if self.view == "VOLT":
            self.vi = (self.vi + n) % len(V_PRESETS)
            self.flash(f"判定の目標: {V_PRESETS[self.vi]:g}V ±{V_TOL * 100:.0f}%")
        elif self.view == "CONT" and self.cont_ok:
            self.cont_ma = clamp_threshold(self.cont_ma + n * CONT_STEP_MA)
            self.flash(f"しきい値: {self.cont_ma:.1f}mA 以上で OK")
        else:
            return
        self.save()

    def need_confirm(self) -> bool:
        return self.view == "CONT" and not self.cont_ok

    def confirm(self) -> None:
        self.cont_ok = True
        self.flash(f"導通: {self.cont_ma:.1f}mA 以上で OK", 3)

    def on_key(self, code: int, repeat: bool):
        if code in (KEY["up"], KEY["down"]):
            self.adjust(1 if code == KEY["up"] else -1)
            return True
        if repeat:
            return False
        if code in (KEY["tab"], KEY["right"]):
            self.step_view(1)
        elif code == KEY["left"]:
            self.step_view(-1)
        elif code in (KEY["1"], KEY["2"], KEY["3"], KEY["4"]):
            self.goto(VIEWS[[KEY["1"], KEY["2"], KEY["3"], KEY["4"]].index(code)])
        elif code == KEY["esc"]:
            self.goto("METER")
        elif code == KEY["enter"]:
            if self.need_confirm():
                self.confirm()
            elif self.view != "CONT":
                self.toggle_hold()
        elif code == KEY["r"]:
            self.reset_stats()
        elif code == KEY["l"]:
            self.toggle_log()
        else:
            return False
        return True

    def on_encoder(self, inp: dict) -> bool:
        """赤（ノブ A）: 回転=画面・押下=確認／リセット。青（ノブ B）: 回転=調整・押下=記録。"""
        self.step_view(inp["red_rot"])
        for _ in range(inp["red_press"]):
            if self.need_confirm():
                self.confirm()
            else:
                self.reset_stats()
        self.adjust(inp["blue_rot"])
        for _ in range(inp["blue_press"]):
            self.toggle_log()
        return any(inp.values())

    def tick(self) -> bool:
        changed = self.ingest()
        changed |= self.on_encoder(self.enc.drain())
        now = time.time()
        if changed or now - self.last_draw >= 0.5:
            self.last_draw = now
            return True
        return False

    def close(self) -> None:
        path = self.log.stop()
        if path:
            print(f"saved {path}", file=sys.stderr)
        if self.src is not None:
            self.src.close()
            self.src = None

    # ---- 描画 ----
    def render(self) -> Image.Image:
        img, d = new_canvas()
        self.draw_header(d)
        if self.need_confirm():
            self.draw_confirm(d)
        elif not self.draw_status_msg(d):
            {"METER": self.draw_meter, "VOLT": self.draw_volt, "GRAPH": self.draw_graph,
             "CONT": self.draw_cont}[self.view](d)
        if time.time() < self.msg_until:
            hint = self.msg
        elif self.need_confirm():
            hint = "Enter／赤ノブ押下 続行   Esc 戻る"
        else:
            hint = {"METER": "Z/C 画面  Enter 保持  R リセット  L 記録",
                    "VOLT": "F/X 目標 3.3/5/12V  Enter 保持  R リセット  L 記録",
                    "GRAPH": "Z/C 画面  L 記録  R リセット",
                    "CONT": "F/X しきい値  Z/C 画面  L 記録"}[self.view]
        footer(d, hint)
        return img

    def draw_header(self, d: ImageDraw.ImageDraw) -> None:
        d.rectangle((0, 0, 320, 15), fill=THEME["panel"])
        fb, fs, fm = font(12, "bold"), font(11), font(11, "mono")
        d.text((4, 1), "TESTER", font=fb, fill=THEME["accent"])
        d.text((58, 1), VIEW_TITLE[self.view], font=fs, fill=THEME["fg"])
        x = 58 + text_w(fs, VIEW_TITLE[self.view]) + 8
        if self.hold is not None and self.view in ("METER", "VOLT"):
            d.rounded_rectangle((x, 1, x + 40, 14), radius=3, outline=THEME["accent"])
            d.text((x + 5, 1), "HOLD", font=font(10, "bold"), fill=THEME["accent"])
            x += 48
        if self.log.active:
            blink = int(time.time()) % 2 == 0
            d.ellipse((x, 4, x + 8, 12), fill=THEME["bad"] if blink else THEME["panel"])
            d.text((x + 11, 2), f"REC {self.log.rows}", font=fm, fill=THEME["bad"])
        st = self.src.status() if self.src is not None else {"state": "off", "transport": None}
        name = TRANSPORT.get(st["transport"], "—")
        if st["transport"] == "ble" and self.bat is not None and self.bat.pct >= 0:
            name += f" {self.bat.pct}%"      # BLE のときは CoreS3 が電池で動いていることが多い
        col = THEME["good"] if st["state"] == "ok" and self.fresh() else \
            THEME["warn"] if st["state"] in ("wait", "error", "ok") else THEME["bad"]
        clock = time.strftime("%H:%M")
        cx = 316 - text_w(fm, clock)
        d.text((cx, 2), clock, font=fm, fill=THEME["dim"])
        rx = cx - 8 - text_w(fs, name)
        d.text((rx, 1), name, font=fs, fill=THEME["dim"])
        d.ellipse((rx - 10, 5, rx - 4, 11), fill=col)

    def draw_status_msg(self, d: ImageDraw.ImageDraw) -> bool:
        """測定値が無いときの案内。描いたら True。"""
        if self.fresh() or (self.hold is not None and self.view in ("METER", "VOLT")):
            return False
        st = self.src.status() if self.src is not None else {"state": "off", "error": None, "detail": ""}
        if st["state"] == "nodata":
            title, col = "CoreS3 の受信部を使えません", THEME["bad"]
        elif self.ina_missing and st["state"] == "ok":
            title, col = "INA226 の値がありません", THEME["warn"]
        elif st["state"] == "error":
            title, col = "CoreS3 からデータが来ません", THEME["warn"]
        else:
            title, col = "CoreS3 を待っています…", THEME["fg"]
        sub = "ユニットが CoreS3 の Port A に挿さっているか確かめてください" if self.ina_missing \
            and st["state"] == "ok" else (st.get("error") or st.get("detail") or "")
        d.text((8, BODY_TOP + 8), title, font=font(16, "bold"), fill=col)
        d.text((8, BODY_TOP + 34), truncate(font(10), sub, 304), font=font(10), fill=THEME["dim"])
        f11 = font(11)
        d.text((8, BODY_TOP + 58), "INA226 は CoreS3 の Port A に挿す。CoreS3 は本体の", font=f11, fill=THEME["fg"])
        d.text((8, BODY_TOP + 74), "USB-A につなぐか、電源を入れて BLE（CZ-FRONT）で受ける", font=f11,
               fill=THEME["fg"])
        d.text((8, BODY_TOP + 94), "CoreS3 が TIMER の画面のあいだは送られてきません", font=font(10),
               fill=THEME["dim"])
        return True

    def draw_meter(self, d: ImageDraw.ImageDraw) -> None:
        s = self.shown()
        live = self.fresh() or self.hold is not None
        fv, fu, fl, fm = font(34, "bold"), font(16, "bold"), font(13, "bold"), font(10, "mono")
        rows = (("V", fmt_volt, s.v, self.st["v"], THEME["accent"]),
                ("I", fmt_amp, s.i, self.st["i"], THEME["warn"]),
                ("P", fmt_watt, s.p, self.st["p"], THEME["good"]))
        d.line((232, BODY_TOP + 3, 232, BODY_BOTTOM - 3), fill=THEME["line"])
        for k, (label, fmt, val, st, col) in enumerate(rows):
            y = BODY_TOP + k * 46
            if k:
                d.line((4, y, 316, y), fill=THEME["line"])
            num, unit = fmt(val)
            d.text((8, y + 15), label, font=fl, fill=col)
            d.text((180 - text_w(fv, num), y + 1), num, font=fv, fill=THEME["fg"] if live else THEME["dim"])
            d.text((186, y + 17), unit, font=fu, fill=col)
            d.text((238, y + 8), "max", font=fm, fill=THEME["dim"])
            d.text((238, y + 24), "min", font=fm, fill=THEME["dim"])
            for dy, x in ((8, st.max), (24, st.min)):
                t = joined(fmt(x))
                d.text((316 - text_w(fm, t), y + dy), t, font=fm, fill=THEME["fg"])

    def draw_volt(self, d: ImageDraw.ImageDraw) -> None:
        s = self.shown()
        target = V_PRESETS[self.vi]
        lv, dev = judge_voltage(s.v, target)
        label, key = JUDGE[lv]
        col = THEME[key]
        d.rectangle((0, BODY_TOP, 4, BODY_TOP + 82), fill=col)
        fb = font(50, "bold")
        num = fmt_volt(s.v)[0]
        d.text((12, BODY_TOP - 6), num, font=fb, fill=THEME["fg"] if lv == "open" else col)
        d.text((16 + text_w(fb, num), BODY_TOP + 22), "V", font=font(20, "bold"), fill=col)
        fs = font(12, "bold")
        bw = text_w(fs, label) + 10
        d.rounded_rectangle((12, BODY_TOP + 60, 12 + bw, BODY_TOP + 77), radius=3, fill=col)
        d.text((17, BODY_TOP + 61), label, font=fs, fill=THEME["bg"])
        d.text((20 + bw, BODY_TOP + 62), f"目標 {target:g}V ±{V_TOL * 100:.0f}%", font=font(11), fill=THEME["fg"])
        # 右の列: ずれ・統計
        x0 = 212
        d.line((x0 - 6, BODY_TOP + 2, x0 - 6, BODY_TOP + 84), fill=THEME["line"])
        fl, fv = font(11), font(13, "bold")
        st = self.st["v"]
        rows = [("ずれ", "—" if dev is None else f"{dev:+.1f}%"), ("Max", joined(fmt_volt(st.max))),
                ("Min", joined(fmt_volt(st.min))), ("平均", joined(fmt_volt(st.avg)))]
        y = BODY_TOP + 4
        for k, v in rows:
            d.text((x0, y + 2), k, font=fl, fill=THEME["dim"])
            d.text((316 - text_w(fv, v), y), v, font=fv, fill=THEME["fg"])
            y += 20
        # 下: 目標 ±10% のバー（緑の帯が ±5%）
        y = BODY_TOP + 96
        x1, x2 = 12, 316
        lo, hi = target * 0.9, target * 1.1
        d.rectangle((x1, y, x2, y + 8), outline=THEME["line"])
        a = x1 + (x2 - x1) * 0.25
        b = x1 + (x2 - x1) * 0.75
        d.rectangle((a, y + 1, b, y + 7), fill=(30, 70, 40))
        d.line(((x1 + x2) / 2, y - 2, (x1 + x2) / 2, y + 10), fill=THEME["line"])
        if lv not in ("open", "none"):
            r = max(0.0, min(1.0, (s.v - lo) / (hi - lo)))
            mx = x1 + (x2 - x1) * r
            d.rectangle((mx - 2, y - 2, mx + 2, y + 10), fill=col)
        f10 = font(10, "mono")
        for x, t in ((x1, f"{lo:.2f}"), ((x1 + x2) / 2 - 12, f"{target:.2f}"), (x2 - text_w(f10, f"{hi:.2f}"),
                                                                              f"{hi:.2f}")):
            d.text((x, y + 13), t, font=f10, fill=THEME["dim"])
        d.text((12, y + 28), "電流と電力はこの画面では表示しません（プローブ用）", font=font(10), fill=THEME["dim"])

    def draw_graph(self, d: ImageDraw.ImageDraw) -> None:
        now = time.time()
        pts = self.hist.window(GRAPH_SPAN, now)
        s = self.cur
        amp = max((abs(p[2]) for p in pts), default=0.0) >= 0.9995
        plots = ((BODY_TOP + 3, BODY_TOP + 66, 1, 1.0, 0.1, "V", THEME["accent"], joined(fmt_volt(s.v))),
                 (BODY_TOP + 73, BODY_BOTTOM - 3, 2, 1.0 if amp else 1000.0, 1.0 if amp else 2.0,
                  "A" if amp else "mA", THEME["warn"], joined(fmt_amp(s.i))))
        x0, x1 = 44, 252
        fm, fc = font(9, "mono"), font(11, "bold")
        for y0, y1, idx, scale, min_span, unit, col, cur in plots:
            d.rectangle((x0, y0, x1, y1), outline=THEME["line"])
            vals = [p[idx] * scale for p in pts]
            lo, hi = axis_range(vals, min_span)
            digits = 2 if hi - lo < 10 else 1 if hi - lo < 100 else 0
            for v, y in ((hi, y0 - 1), (lo, y1 - 10)):
                t = f"{v:.{digits}f}"
                d.text((x0 - 3 - text_w(fm, t), y), t, font=fm, fill=THEME["dim"])
            d.text((2, (y0 + y1) / 2 - 6), unit, font=font(11, "bold"), fill=col)
            if lo < 0 < hi:
                yz = y1 - (0 - lo) / (hi - lo) * (y1 - y0)
                for x in range(x0 + 1, x1, 6):
                    d.line((x, yz, min(x + 3, x1 - 1), yz), fill=THEME["line"])
            if len(pts) > 1:
                line = [(x1 - (now - p[0]) / GRAPH_SPAN * (x1 - x0),
                         y1 - 1 - (v - lo) / (hi - lo) * (y1 - y0 - 2)) for p, v in zip(pts, vals)]
                d.line(line, fill=col, width=2)
            d.text((316 - text_w(fc, cur), y0 + 2), cur, font=fc, fill=col)
            for k, (name, x) in enumerate((("max", max(vals, default=None)), ("min", min(vals, default=None)))):
                t = "—" if x is None else f"{x:.{digits}f}"
                d.text((x1 + 6, y0 + 22 + k * 13), name, font=fm, fill=THEME["dim"])
                d.text((316 - text_w(fm, t), y0 + 22 + k * 13), t, font=fm, fill=THEME["fg"])
        d.text((316 - text_w(font(9), f"直近 {GRAPH_SPAN} 秒"), BODY_BOTTOM - 13), f"直近 {GRAPH_SPAN} 秒", font=font(9),
               fill=THEME["dim"])

    def draw_confirm(self, d: ImageDraw.ImageDraw) -> None:
        d.rectangle((0, BODY_TOP, 4, BODY_BOTTOM), fill=THEME["warn"])
        d.text((12, BODY_TOP + 6), "導通チェックの前に", font=font(16, "bold"), fill=THEME["warn"])
        f12, f11 = font(12), font(11)
        d.text((12, BODY_TOP + 34), "5V と IN＋ の間に 1kΩ の抵抗を入れましたか？", font=f12, fill=THEME["fg"])
        d.text((12, BODY_TOP + 56), "抵抗なしで 5V をつなぐと大きな電流が流れ、", font=f11, fill=THEME["dim"])
        d.text((12, BODY_TOP + 72), "ユニットのヒューズが働くことがあります。", font=f11, fill=THEME["dim"])
        d.text((12, BODY_TOP + 98), "入れてあれば Enter（赤ノブ押下）で続行", font=font(12, "bold"),
               fill=THEME["accent"])

    def draw_cont(self, d: ImageDraw.ImageDraw) -> None:
        s = self.cur
        lv = continuity(s.i, self.cont_ma)
        col = THEME["good"] if lv == "ok" else THEME["bad"]
        text = "OK" if lv == "ok" else "NG"
        d.rectangle((0, BODY_TOP, 4, BODY_BOTTOM), fill=col)
        fb = font(72, "bold")
        d.text((104 - text_w(fb, text) / 2, BODY_TOP + 4), text, font=fb, fill=col)
        d.text((14, BODY_TOP + 106), "導通あり" if lv == "ok" else "導通なし（電流がしきい値に届かない）",
               font=font(11), fill=THEME["fg"])
        x0 = 212
        d.line((x0 - 6, BODY_TOP + 2, x0 - 6, BODY_BOTTOM - 4), fill=THEME["line"])
        fl, fv = font(11), font(13, "bold")
        rows = [("電流", joined(fmt_amp(s.i))), ("電圧", joined(fmt_volt(s.v))),
                ("しきい値", f"{self.cont_ma:.1f}mA")]
        y = BODY_TOP + 6
        for k, v in rows:
            d.text((x0, y), k, font=fl, fill=THEME["dim"])
            d.text((316 - text_w(fv, v), y + 15), v, font=fv, fill=THEME["fg"])
            y += 40


def main() -> None:
    ap = argparse.ArgumentParser(description="App13 tester (CardputerZero)")
    how = ap.add_mutually_exclusive_group()
    how.add_argument("--usb", action="store_true", help="USB だけで受ける")
    how.add_argument("--ble", action="store_true", help="BLE だけで受ける（USB がつながっていても読まない）")
    ap.add_argument("--port", default=None, help="CoreS3 のシリアルポート（既定は /dev/ttyACM* を探す）")
    ap.add_argument("--log-dir", default=os.path.expanduser("~/tester_logs"))
    ap.add_argument("--demo", action="store_true", help="疑似データで動かす（PC での画面確認用）")
    ap.add_argument("--view", choices=VIEWS, default="METER")
    ap.add_argument("--version", action="version", version=VERSION)
    common_args(ap, "tester")
    args = ap.parse_args()

    if args.demo:
        src = DemoSource().start()
    else:
        from cores3_bridge import CoreS3Link
        src = CoreS3Link(mode="usb" if args.usb else "ble" if args.ble else "auto", port=args.port).start()
    app = TesterApp(load_config(), src, args.log_dir, persist=not args.demo)
    if args.view != app.view:
        app.goto(args.view)
    run(app, args)


if __name__ == "__main__":
    main()
