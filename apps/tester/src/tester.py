#!/usr/bin/env python3
"""App13 テスター（CardputerZero・320×170 フレームバッファ UI）。

M5Stack INA226 ユニットで DC の電圧・電流・電力を測る。ユニットは CoreS3 の Port A につなぎ、
CoreS3 フロントエンド（firmware/cores3-frontend）が送る JSON の ina を USB か BLE で受ける
（USB がつながっていれば USB、無ければ BLE。--usb／--ble で固定）。DC 30V まで。AC は測れない。

画面: 1=V/A/W / 2=電圧（3.3・5・12V の判定）/ 3=グラフ（直近 30 秒）/ 4=導通 / 5=突入電流（Z/C・Tab で切替）
キー: Enter 値の保持・導通の確認・突入電流の待機と中止 / R Min・Max・平均をリセット / L CSV 記録 /
      F/X 電圧のプリセット・導通と突入電流のしきい値 / A 平均回数 / 0 ゼロ点（BS で解除）/ B 導通の音 /
      Esc V/A/W へ / S 画面保存 / Q 終了
ノブ: 赤 回転=画面 押下=リセット・導通の確認・突入電流の待機 / 青 回転=プリセット・しきい値 押下=記録

平均回数・突入電流・音・LED は CoreS3 へ指示を送るので、CoreS3 の FW 0.10.0 以降が要る。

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
from collections import deque

from PIL import Image, ImageDraw

_HERE = os.path.dirname(os.path.abspath(__file__))
for p in (os.path.join(_HERE, "..", "..", "..", "shared"), os.path.join(_HERE, "..", "shared")):
    if os.path.isdir(p):
        sys.path.insert(0, os.path.abspath(p))
sys.path.insert(0, _HERE)

from cores3_bridge import CaptureAssembler  # noqa: E402
from fb_ui import KEY, THEME, common_args, font, footer, new_canvas, run, text_w, truncate  # noqa: E402
from input_encoder import EncoderAccumulator  # noqa: E402
from meter import (AVG_STEPS, CAP_DEFAULT_MA, CAP_THRESHOLDS_MA, CONT_DEFAULT_MA, CONT_STEP_MA,  # noqa: E402
                   V_PRESETS, V_TOL, ZERO_SAMPLES, CsvLog, DemoSource, History, Sample, Stats, axis_range,
                   clamp_threshold, continuity, fmt_amp, fmt_volt, fmt_watt, joined, judge_voltage,
                   led_color, save_capture_csv, zero_from)

VERSION = "0.2.1"
VIEWS = ["METER", "VOLT", "GRAPH", "CONT", "INRUSH"]
VIEW_TITLE = {"METER": "V/A/W", "VOLT": "電圧", "GRAPH": "グラフ", "CONT": "導通", "INRUSH": "突入"}
VIEW_KEYS = ("1", "2", "3", "4", "5")
# 画面ごとの結線（HANDOFF §App13「接続パターン」）。グラフはどの結線でも使う
PATTERN = {"METER": 1, "VOLT": 2, "CONT": 3, "INRUSH": 1}
PATTERN_TEXT = {1: "結線1 電源と負荷の間に直列（IN→OUT）",
                2: "結線2 OUT＋／OUT− をプローブに",
                3: "結線3 5V→1kΩ→IN＋・OUT をプローブに"}
PATTERN_TITLE = {1: "結線 1: 電源と負荷の間に直列", 2: "結線 2: OUT 側だけをプローブに",
                 3: "結線 3: 5V と 1kΩ を IN 側に"}
# 結線ごとに挿す端子台（HANDOFF §App13「プラガブル端子台によるモジュール運用」）。
# 端子台 D（精度確認・100Ω 内蔵）は専用の画面が無く、結線 1 の画面で測る
PATTERN_BLOCK = {1: ("端子台 A", "精度確認は 端子台 D"), 2: ("端子台 B", ""), 3: ("端子台 C", "1kΩ 内蔵")}
CONFIG = os.path.expanduser("~/.config/cardputerzero/tester.json")
BODY_TOP, BODY_BOTTOM = 17, 156
STALE_SEC = 3.0
GRAPH_SPAN = 30
NOTICE_SEC = 3.0
LED_RESEND_SEC = 5.0
TRANSPORT = {"usb": "USB", "ble": "BLE", "demo": "デモ"}
JUDGE = {"ok": ("OK", "good"), "low": ("低い", "bad"), "high": ("高い", "bad"),
         "open": ("入力なし", "dim"), "none": ("—", "dim")}
NEED_FW = "CoreS3 の FW 0.10.0 以降が必要です"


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
        self.log_dir = log_dir
        try:
            self.vi = min(max(int(cfg.get("v_preset", 1)), 0), len(V_PRESETS) - 1)
            self.cont_ma = clamp_threshold(float(cfg.get("cont_ma", CONT_DEFAULT_MA)))
            ma = int(cfg.get("cap_ma", CAP_DEFAULT_MA))
            self.cap_ti = CAP_THRESHOLDS_MA.index(ma) if ma in CAP_THRESHOLDS_MA else \
                CAP_THRESHOLDS_MA.index(CAP_DEFAULT_MA)
            self.zero = {str(k): float(v) for k, v in (cfg.get("zero") or {}).items()}
        except (TypeError, ValueError, AttributeError):
            self.vi, self.cont_ma, self.zero = 1, CONT_DEFAULT_MA, {}
            self.cap_ti = CAP_THRESHOLDS_MA.index(CAP_DEFAULT_MA)
        self.beep_on = bool(cfg.get("beep", True))
        self.enc = EncoderAccumulator()
        self.st = {"v": Stats(), "i": Stats(), "p": Stats()}
        self.hist = History()
        self.log = CsvLog(log_dir)
        self.view = "METER"
        self.pattern = None                  # 今の結線（最後に案内したもの）
        self.cont_ok = False                 # 導通: 1kΩ の確認を済ませたか
        self.cont_prev = "ng"                # 導通: 直前の判定（NG→OK で音を鳴らす）
        self.cur: Sample | None = None
        self.hold: Sample | None = None
        self.raw_i: deque = deque(maxlen=ZERO_SAMPLES)   # ゼロ点を引く前の電流
        self.bat = None
        self.ina_missing = False
        # CoreS3 から届く状態（FW 0.10.0〜。旧 FW では None のまま）
        self.fw = None
        self.unit = None                     # "10A"／"1A"
        self.avg = None
        self.cap_state = 0                   # 0=なし 1=待機 2=記録中 3=結果あり
        self.cap_id = None
        self.last_frame = 0.0
        # 突入電流
        self.cap = None                      # 最後に受けた波形
        self.cap_path = None
        self.cap_asm = CaptureAssembler()
        self.cap_retry = 0
        self.cap_asked = 0.0
        # 案内・LED
        self.msg, self.msg_until = "", 0.0
        self.icon_pat, self.icon_changed, self.icon_until = None, False, 0.0
        self.led_sent, self.led_at = None, 0.0
        self.last_draw = 0.0
        self.announce()

    # ---- 共通 ----
    def flash(self, text: str, sec: float = 2.5) -> None:
        self.msg, self.msg_until = text, time.time() + sec

    def save(self) -> None:
        if not self.persist:
            return
        self.cfg.update({"v_preset": self.vi, "cont_ma": self.cont_ma, "cap_ma": CAP_THRESHOLDS_MA[self.cap_ti],
                         "zero": self.zero, "beep": self.beep_on})
        save_config(self.cfg)

    def fresh(self) -> bool:
        return self.cur is not None and time.time() - self.cur.ts < STALE_SEC

    def linked(self) -> bool:
        return time.time() - self.last_frame < STALE_SEC

    def shown(self) -> Sample | None:
        return self.hold if self.hold is not None else self.cur

    def capturing(self) -> bool:
        return self.cap_state in (1, 2)

    def zero_off(self) -> float:
        return self.zero.get(self.unit or "?", 0.0)

    def cmd(self, text: str, quiet: bool = False) -> bool:
        """CoreS3 へ指示を送る。FW が古い・つながっていないときは送らずに False。"""
        if self.fw is None or not self.linked() or self.src is None or not hasattr(self.src, "send"):
            if not quiet:
                self.flash(NEED_FW if self.fw is None and self.linked() else "CoreS3 とつながっていません")
            return False
        return bool(self.src.send(text))

    # ---- 測定値 ----
    def ingest(self) -> bool:
        got = self.src.drain() if self.src is not None else []
        for ts, fr in got:
            self.last_frame = ts
            self.enc.feed(fr.encoders)
            if fr.bat is not None:
                self.bat = fr.bat
            self.fw = fr.fw
            if fr.cap_state is not None:
                self.cap_state, self.cap_id = fr.cap_state, fr.cap_id
            a = fr.ina
            if a is not None:
                self.unit, self.avg = a.unit, a.avg
            if a is None or a.v is None or a.i is None:
                self.ina_missing = not self.capturing()      # 突入電流の待機中は値が来ない
                continue
            self.ina_missing = False
            self.raw_i.append(a.i)
            i = a.i - self.zero_off()
            # 電力は V×I で求める（INA226 の電力レジスタは 8mW 刻みで、小さい負荷では粗い）
            s = Sample(ts, a.v, i, a.v * i)
            self.cur = s
            self.st["v"].add(s.v)
            self.st["i"].add(s.i)
            self.st["p"].add(s.p)
            self.hist.add(s)
            self.log.write(s)
            self.check_continuity(s)
        logs = self.src.drain_logs() if self.src is not None and hasattr(self.src, "drain_logs") else []
        for lg in logs:
            cap = self.cap_asm.feed(lg)
            if cap is not None:
                self.on_capture(cap)
        return bool(got) or bool(logs)

    def check_continuity(self, s: Sample) -> None:
        if self.view != "CONT" or not self.cont_ok:
            return
        lv = continuity(s.i, self.cont_ma)
        if lv == "ok" and self.cont_prev == "ng" and self.beep_on:
            self.cmd("beep 2400 120", quiet=True)
        self.cont_prev = lv

    def on_capture(self, cap) -> None:
        if not cap.complete and self.cap_retry < 2:          # 行が欠けた（BLE の取りこぼし）→ 送り直しを頼む
            self.cap_retry += 1
            self.cmd("cap send", quiet=True)
            return
        self.cap_retry = 0
        off = self.zero.get(cap.unit, 0.0)
        if off:
            cap.samples = [x - off for x in cap.samples]
        self.cap = cap
        try:
            self.cap_path = save_capture_csv(self.log_dir, cap)
            name = os.path.basename(self.cap_path)
        except OSError as ex:
            self.cap_path, name = None, f"保存できません: {ex}"
        self.flash(f"突入電流を記録: ピーク {joined(fmt_amp(cap.peak))}  {name}", 5)

    def poll_capture(self) -> None:
        """CoreS3 に結果があるのに手元に無いとき、送り直しを頼む（接続し直した後など）。"""
        if self.view != "INRUSH" or self.cap_state != 3 or self.cap_id is None:
            return
        if self.cap is not None and self.cap.id == self.cap_id:
            return
        now = time.time()
        if now - self.cap_asked >= 3.0:
            self.cap_asked = now
            self.cmd("cap send", quiet=True)

    # ---- 操作 ----
    def goto(self, view: str) -> None:
        if view == self.view:
            return
        if self.view == "INRUSH" and self.capturing():
            self.cmd("cap off", quiet=True)                  # 画面を離れたら待機をやめる
        self.view = view
        self.cont_ok = False                 # 導通に入るたびに 1kΩ を確かめる
        self.announce()

    def step_view(self, n: int) -> None:
        if n:
            self.goto(VIEWS[(VIEWS.index(self.view) + n) % len(VIEWS)])

    def announce(self) -> None:
        """画面に合う結線を 3 秒知らせる（文字と図）。結線が変わるときはそのことも書く。"""
        pat = PATTERN.get(self.view)
        if pat is None:
            self.icon_until = 0.0
            return
        changed = self.pattern is not None and pat != self.pattern
        self.pattern = pat
        self.flash(("結線を変更→ " if changed else "") + PATTERN_TEXT[pat], NOTICE_SEC)
        self.icon_pat, self.icon_changed, self.icon_until = pat, changed, time.time() + NOTICE_SEC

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

    def toggle_capture(self) -> None:
        if self.capturing():
            if self.cmd("cap off"):
                self.flash("待機を中止")
        elif self.cmd(f"cap arm {CAP_THRESHOLDS_MA[self.cap_ti]}"):
            self.cap_retry = 0
            self.flash(f"待機中: {self.cap_thr_text()} 以上で記録します", 3)

    def cap_thr_text(self) -> str:
        return joined(fmt_amp(CAP_THRESHOLDS_MA[self.cap_ti] / 1000))

    def cycle_avg(self) -> None:
        if self.capturing():
            self.flash("突入電流の待機中は変えられません")
            return
        cur = self.avg if self.avg in AVG_STEPS else AVG_STEPS[-1]
        n = AVG_STEPS[(AVG_STEPS.index(cur) + 1) % len(AVG_STEPS)]
        if self.cmd(f"avg {n}"):
            self.flash(f"平均 {n} 回（少ないほど速く、多いほど値が落ち着く）", 3)

    def set_zero(self) -> None:
        if not self.fresh():
            self.flash("測定値がありません")
            return
        z, why = zero_from(list(self.raw_i))
        if z is None:
            self.flash(why, 3)
            return
        self.zero[self.unit or "?"] = z
        for s in self.st.values():
            s.reset()
        self.save()
        self.flash(f"ゼロ点を記録（{z * 1000:+.2f}mA を差し引く・BS で解除）", 4)

    def clear_zero(self) -> None:
        if self.zero.pop(self.unit or "?", None) is None:
            self.flash("ゼロ点は記録されていません")
            return
        self.save()
        self.flash("ゼロ点を解除")

    def adjust(self, n: int) -> None:
        """電圧: プリセット／導通: しきい値／突入電流: しきい値。"""
        if not n:
            return
        if self.view == "VOLT":
            self.vi = (self.vi + n) % len(V_PRESETS)
            self.flash(f"判定の目標: {V_PRESETS[self.vi]:g}V ±{V_TOL * 100:.0f}%")
        elif self.view == "CONT" and self.cont_ok:
            self.cont_ma = clamp_threshold(self.cont_ma + n * CONT_STEP_MA)
            self.flash(f"しきい値: {self.cont_ma:.1f}mA 以上で OK")
        elif self.view == "INRUSH":
            if self.capturing():
                self.flash("待機中は変えられません（Enter で中止）")
                return
            self.cap_ti = max(0, min(len(CAP_THRESHOLDS_MA) - 1, self.cap_ti + n))
            self.flash(f"しきい値: {self.cap_thr_text()} 以上で記録")
        else:
            return
        self.save()

    def need_confirm(self) -> bool:
        return self.view == "CONT" and not self.cont_ok

    def confirm(self) -> None:
        self.cont_ok = True
        self.cont_prev = "ng"
        self.flash(f"導通: {self.cont_ma:.1f}mA 以上で OK", 3)
        self.icon_until = time.time() + NOTICE_SEC       # 確認の画面の後に結線の図を出す

    def on_key(self, code: int, repeat: bool):
        self.icon_until = 0.0                # 何か押したら結線の図を消す
        if code in (KEY["up"], KEY["down"]):
            self.adjust(1 if code == KEY["up"] else -1)
            return True
        if repeat:
            return False
        if code in (KEY["tab"], KEY["right"]):
            self.step_view(1)
        elif code == KEY["left"]:
            self.step_view(-1)
        elif code in [KEY[k] for k in VIEW_KEYS]:
            self.goto(VIEWS[[KEY[k] for k in VIEW_KEYS].index(code)])
        elif code == KEY["esc"]:
            self.goto("METER")
        elif code == KEY["enter"]:
            if self.need_confirm():
                self.confirm()
            elif self.view == "INRUSH":
                self.toggle_capture()
            elif self.view != "CONT":
                self.toggle_hold()
        elif code == KEY["r"]:
            self.reset_stats()
        elif code == KEY["l"]:
            self.toggle_log()
        elif code == KEY["a"]:
            self.cycle_avg()
        elif code == KEY["0"]:
            self.set_zero()
        elif code == KEY["backspace"]:
            self.clear_zero()
        elif code == KEY["b"]:
            self.beep_on = not self.beep_on
            self.save()
            self.flash("導通の音: " + ("入" if self.beep_on else "切"))
        else:
            return False
        return True

    def on_encoder(self, inp: dict) -> bool:
        """赤（ノブ A）: 回転=画面・押下=確認／待機／リセット。青（ノブ B）: 回転=調整・押下=記録。"""
        if any(inp.values()):
            self.icon_until = 0.0
        self.step_view(inp["red_rot"])
        for _ in range(inp["red_press"]):
            if self.need_confirm():
                self.confirm()
            elif self.view == "INRUSH":
                self.toggle_capture()
            else:
                self.reset_stats()
        self.adjust(inp["blue_rot"])
        for _ in range(inp["blue_press"]):
            self.toggle_log()
        return any(inp.values())

    def update_led(self) -> None:
        """Chain Encoder の LED を今の状態の色にする（変わったときと、5 秒ごとに送り直す）。"""
        if self.fw is None or not self.linked() or not self.enc.seen:
            self.led_sent = None
            return
        now = time.time()
        col = led_color(live=self.fresh() or self.capturing(),
                        rewire=self.icon_changed and now < self.icon_until,
                        ng=self.view == "CONT" and self.cont_ok and self.cont_prev == "ng",
                        armed=self.capturing(), logging=self.log.active)
        if col != self.led_sent or now - self.led_at >= LED_RESEND_SEC:
            if self.cmd(f"led * {col}", quiet=True):
                self.led_sent, self.led_at = col, now

    def tick(self) -> bool:
        changed = self.ingest()
        changed |= self.on_encoder(self.enc.drain())
        self.poll_capture()
        self.update_led()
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
            if self.capturing():
                self.cmd("cap off", quiet=True)
            if self.led_sent not in (None, "000000"):
                self.cmd("led * 000000", quiet=True)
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
             "CONT": self.draw_cont, "INRUSH": self.draw_inrush}[self.view](d)
        now = time.time()
        if now < self.icon_until and not self.need_confirm():
            self.draw_wiring(d, self.icon_pat, self.icon_changed)
        if now < self.msg_until:
            hint = self.msg
        elif self.need_confirm():
            hint = "Enter／赤ノブ押下 続行   Esc 戻る"
        else:
            avg = f"A 平均{self.avg}" if self.avg else "A 平均"
            hint = {"METER": f"Enter 保持 R リセット L 記録 {avg} 0 ゼロ点",
                    "VOLT": f"F/X 目標  Enter 保持  R リセット  L 記録  {avg}",
                    "GRAPH": f"Z/C 画面  L 記録  R リセット  {avg}",
                    "CONT": f"F/X しきい値  B 音 {'入' if self.beep_on else '切'}  L 記録  Z/C 画面",
                    "INRUSH": "Enter 待機／中止  F/X しきい値  Z/C 画面"}[self.view]
        footer(d, hint)
        return img

    def draw_header(self, d: ImageDraw.ImageDraw) -> None:
        d.rectangle((0, 0, 320, 15), fill=THEME["panel"])
        fb, fs, fm = font(12, "bold"), font(11), font(11, "mono")
        d.text((4, 1), "TESTER", font=fb, fill=THEME["accent"])
        d.text((58, 1), VIEW_TITLE[self.view], font=fs, fill=THEME["fg"])
        x = 58 + text_w(fs, VIEW_TITLE[self.view]) + 6
        if self.unit:                        # CoreS3 で選んでいるユニット種別。z はゼロ点を引いている印
            tag = self.unit + ("z" if self.zero_off() else "")
            d.text((x, 3), tag, font=font(9, "mono"), fill=THEME["warn"] if self.zero_off() else THEME["dim"])
            x += text_w(font(9, "mono"), tag) + 6
        if self.hold is not None and self.view in ("METER", "VOLT"):
            d.rounded_rectangle((x, 1, x + 40, 14), radius=3, outline=THEME["accent"])
            d.text((x + 5, 1), "HOLD", font=font(10, "bold"), fill=THEME["accent"])
            x += 46
        if self.log.active:
            blink = int(time.time()) % 2 == 0
            d.ellipse((x, 4, x + 8, 12), fill=THEME["bad"] if blink else THEME["panel"])
            d.text((x + 11, 2), f"REC {self.log.rows}", font=fm, fill=THEME["bad"])
        st = self.src.status() if self.src is not None else {"state": "off", "transport": None}
        name = TRANSPORT.get(st["transport"], "—")
        if st["transport"] == "ble" and self.bat is not None and self.bat.pct >= 0:
            name += f" {self.bat.pct}%"      # BLE のときは CoreS3 が電池で動いていることが多い
        col = THEME["good"] if st["state"] == "ok" and self.linked() else \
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
        if self.view == "INRUSH" and self.linked():          # 待機中は測定値が来ないが、画面は出す
            return False
        st = self.src.status() if self.src is not None else {"state": "off", "error": None, "detail": ""}
        sub = st.get("error") or st.get("detail") or ""
        if st["state"] == "nodata":
            title, col = "CoreS3 の受信部を使えません", THEME["bad"]
        elif self.capturing() and self.linked():
            title, col = "突入電流の待機中です", THEME["warn"]
            sub = "待機中は電圧・電流の表示が止まります。5 の画面で Enter を押すと中止します"
        elif self.ina_missing and st["state"] == "ok":
            title, col = "INA226 の値がありません", THEME["warn"]
            sub = "ユニットが CoreS3 の Port A に挿さっているか確かめてください"
        elif st["state"] == "error":
            title, col = "CoreS3 からデータが来ません", THEME["warn"]
        else:
            title, col = "CoreS3 を待っています…", THEME["fg"]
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

    def draw_inrush(self, d: ImageDraw.ImageDraw) -> None:
        f11, fbd, fm = font(11), font(12, "bold"), font(9, "mono")
        if self.fw is None:
            d.text((8, BODY_TOP + 8), "突入電流の記録は使えません", font=font(16, "bold"), fill=THEME["warn"])
            d.text((8, BODY_TOP + 36), NEED_FW, font=f11, fill=THEME["fg"])
            return
        # 上の行: 状態
        if self.cap_state == 1:
            blink = int(time.time() * 2) % 2 == 0
            d.ellipse((6, BODY_TOP + 5, 14, BODY_TOP + 13), fill=THEME["warn"] if blink else THEME["bg"])
            d.text((20, BODY_TOP + 1), f"待機中  {self.cap_thr_text()} 以上で記録", font=fbd, fill=THEME["warn"])
        elif self.cap_state == 2:
            d.text((6, BODY_TOP + 1), "記録中…", font=fbd, fill=THEME["bad"])
        else:
            d.text((6, BODY_TOP + 1), f"Enter で待機   しきい値 {self.cap_thr_text()}", font=fbd,
                   fill=THEME["fg"])
        c = self.cap
        if c is None:
            lines = ("電源を入れた瞬間などの、短い大きな電流を記録します。",
                     "1. 結線 1（電源と負荷の間に直列）にする",
                     "2. Enter で待機にしてから、負荷の電源を入れる",
                     "3. しきい値を超えた前後 約 0.25 秒を表示・保存します",
                     "待機中は電圧・電流の表示が止まります。")
            for k, t in enumerate(lines):
                d.text((8, BODY_TOP + 24 + k * 17), t, font=f11, fill=THEME["dim"] if k in (0, 4) else THEME["fg"])
            return
        # 波形
        x0, x1, y0, y1 = 44, 236, BODY_TOP + 20, BODY_BOTTOM - 13
        amp = abs(c.peak) >= 0.9995
        scale = 1.0 if amp else 1000.0
        vals = [x * scale for x in c.samples]
        lo, hi = axis_range(vals + [0.0], 1.0 if amp else 2.0)
        t0, t1 = c.time_ms(0), max(c.time_ms(len(vals) - 1), c.time_ms(0) + 1.0)
        d.rectangle((x0, y0, x1, y1), outline=THEME["line"])
        digits = 2 if hi - lo < 10 else 1 if hi - lo < 100 else 0

        def tx(ms: float) -> float:
            return x0 + (ms - t0) / (t1 - t0) * (x1 - x0)

        def ty(v: float) -> float:
            return y1 - 1 - (v - lo) / (hi - lo) * (y1 - y0 - 2)
        for v, y in ((hi, y0 - 1), (lo, y1 - 10)):
            t = f"{v:.{digits}f}"
            d.text((x0 - 3 - text_w(fm, t), y), t, font=fm, fill=THEME["dim"])
        d.text((2, (y0 + y1) / 2 - 6), "A" if amp else "mA", font=font(11, "bold"), fill=THEME["warn"])
        d.line((tx(0), y0 + 1, tx(0), y1 - 1), fill=THEME["line"])              # しきい値を超えた時刻
        yt = ty((1 if c.peak >= 0 else -1) * c.thr * scale)                     # しきい値の線
        if y0 < yt < y1:
            for x in range(x0 + 1, x1, 6):
                d.line((x, yt, min(x + 3, x1 - 1), yt), fill=THEME["bad"])
        if len(vals) > 1:
            d.line([(tx(c.time_ms(k)), ty(v)) for k, v in enumerate(vals)], fill=THEME["warn"], width=1)
        for ms, anchor in ((t0, x0), (t1, x1 - text_w(fm, f"{t1:.0f}ms"))):
            d.text((anchor, y1 + 1), f"{ms:.0f}ms", font=fm, fill=THEME["dim"])
        # 右の列
        rate = c.rate_hz
        rows = [("ピーク", joined(fmt_amp(c.peak)), THEME["warn"]),
                (f"{joined(fmt_amp(c.thr))}以上", f"{c.above_ms:.1f}ms", THEME["fg"]),
                ("読む速さ", "—" if rate is None else f"{rate / 1000:.2f}kHz", THEME["fg"]),
                ("最大の間隔", f"{c.gap_us / 1000:.1f}ms", THEME["fg"])]
        fl, fv = font(9), font(11, "bold")
        y = BODY_TOP + 20
        for k, v, col in rows:
            d.text((242, y), k, font=fl, fill=THEME["dim"])
            d.text((316 - text_w(fv, v), y + 11), v, font=fv, fill=col)
            y += 27
        if not c.complete:
            d.text((x0 + 4, y0 + 2), f"{c.missing} 点が届いていません", font=font(10), fill=THEME["bad"])

    def draw_wiring(self, d: ImageDraw.ImageDraw, pat: int, changed: bool) -> None:
        """結線の小さな図を重ねて描く（3 秒）。左が IN 側、右が OUT 側。赤が＋、灰色が−。"""
        bx0, by0, bx1, by1 = 24, 24, 296, 152
        d.rounded_rectangle((bx0, by0, bx1, by1), radius=6, fill=THEME["panel"],
                            outline=THEME["warn"] if changed else THEME["accent"], width=2)
        title = ("結線を変更 → " if changed else "") + PATTERN_TITLE[pat]
        d.text((bx0 + 10, by0 + 5), title, font=font(11, "bold"), fill=THEME["warn"] if changed else THEME["fg"])
        f9, f10 = font(9, "mono"), font(10)
        red, gray = THEME["bad"], THEME["dim"]
        ux0, ux1, yp, yn = 130, 190, by0 + 44, by0 + 84          # ユニットの箱と、＋／−の線の高さ
        d.rectangle((ux0, by0 + 30, ux1, by0 + 98), outline=THEME["fg"])
        d.text(((ux0 + ux1) / 2 - text_w(f10, "INA226") / 2, by0 + 58), "INA226", font=f10, fill=THEME["fg"])
        for x, t in ((ux0 + 3, "IN+"), (ux1 - 3 - text_w(f9, "OUT+"), "OUT+")):
            d.text((x, yp - 6), t, font=f9, fill=red)
        for x, t in ((ux0 + 3, "IN-"), (ux1 - 3 - text_w(f9, "OUT-"), "OUT-")):
            d.text((x, yn - 6), t, font=f9, fill=gray)

        def block(x0: int, text: str, sub: str = "") -> None:
            d.rectangle((x0, by0 + 34, x0 + 56, by0 + 94), outline=THEME["line"], fill=THEME["bg"])
            d.text((x0 + 28 - text_w(f10, text) / 2, by0 + 50 if sub else by0 + 57), text, font=f10, fill=THEME["fg"])
            if sub:
                fs9 = font(9)
                d.text((x0 + 28 - text_w(fs9, sub) / 2, by0 + 66), sub, font=fs9, fill=THEME["dim"])

        lx, rx = bx0 + 12, bx1 - 68
        if pat in (1, 3):                                         # IN 側
            block(lx, "電源" if pat == 1 else "5V", "" if pat == 1 else "GND")
            d.line((lx + 56, yp, ux0, yp), fill=red, width=2)
            d.line((lx + 56, yn, ux0, yn), fill=gray, width=2)
            if pat == 3:                                          # ＋の線に 1kΩ
                d.rectangle((lx + 66, yp - 7, lx + 96, yp + 7), fill=THEME["bg"], outline=THEME["warn"])
                d.text((lx + 69, yp - 6), "1kΩ", font=f9, fill=THEME["warn"])
        else:
            d.text((lx + 4, by0 + 58), "つながない", font=f10, fill=THEME["dim"])
        block(rx, "負荷" if pat == 1 else "測る所" if pat == 2 else "配線", "" if pat == 1 else "プローブ")
        d.line((ux1, yp, rx, yp), fill=red, width=2)
        d.line((ux1, yn, rx, yn), fill=gray, width=2)
        name, note = PATTERN_BLOCK[pat]                           # 挿す端子台の名前
        fb = font(12, "bold")
        w = text_w(fb, name) + (8 + text_w(f10, note) if note else 0)
        x = (bx0 + bx1) / 2 - w / 2
        d.text((x, by0 + 106), name, font=fb, fill=THEME["accent"])
        if note:
            d.text((x + text_w(fb, name) + 8, by0 + 108), note, font=f10, fill=THEME["dim"])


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
