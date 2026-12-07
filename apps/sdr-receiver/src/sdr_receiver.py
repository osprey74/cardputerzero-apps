#!/usr/bin/env python3
"""App10 SDR 受信機（CardputerZero・320×170 フレームバッファ UI・RTL-SDR）。

uConsole で作った受信部（bcl_log/bcl_log/sdr.py・ui.py の RX と SCOPE）を CardputerZero に移したもの。
受信のみで、送信はしない。BCL ログ（UpNote への投稿）はまだ載せていない。

画面: 1=RX（周波数・局名・S メータ）/ 2=SCOPE（スペクトラム＋ウォーターフォール）/
      3=LIST（既知局の一覧・選ぶとバンドと周波数を合わせる）。Tab で順に切替
Chain Encoder（CoreS3 経由・あれば自動で使う）: 赤を回す=同調（LIST では選択）/ 青を回す=バンド（LIST では 1 ページ送り）/
      青を押す=RX では受信の開始・停止、SCOPE では幅 / 赤を押す=画面の切替（LIST では選んだ局へ）
キー: ←→（Z/C）同調 / ↑↓（F/X）同調×10（LIST では ↑↓ 選択（端で反対側へ）・←→ ページ・Enter 決定・Esc 選局せずに戻る）/ B バンド（FM・MW・SW）/ Enter 受信の開始・停止 /
      G ゲイン（自動→43.9→38.6→29.7→19.7dB・バンドを選ぶと AM は 43.9・FM は自動に戻る）/ W スコープの幅（±144k・±12k）/ S 画面保存 / Q 終了

使い方:
  python3 sdr_receiver.py                          # 実機（ランチャーから起動）
  python3 sdr_receiver.py --demo --headless --script "2 tab; 3 shot /tmp/a.png; 4 quit"
"""
from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import time

import numpy as np
from PIL import Image

_HERE = os.path.dirname(os.path.abspath(__file__))
for p in (os.path.join(_HERE, "..", "..", "..", "shared"), os.path.join(_HERE, "..", "shared")):
    if os.path.isdir(p):
        sys.path.insert(0, os.path.abspath(p))
sys.path.insert(0, _HERE)

from fb_ui import KEY, THEME, common_args, font, footer, header, new_canvas, run, text_w, truncate  # noqa: E402
import radio  # noqa: E402
import rtl  # noqa: E402
import stationlist  # noqa: E402

try:
    from input_encoder import CoreS3EncoderInput  # noqa: E402
except ImportError:                                # PC で shared が無いときなど
    CoreS3EncoderInput = None

VIEWS = ["RX", "SCOPE", "LIST"]
LIST_Y0, LIST_ROW, LIST_ROWS = 18, 17, 8   # LIST の行（18〜154・フッタの上まで）
SPEC_Y0, SPEC_H = 32, 40          # スペクトラムの描画域
WF_Y, WF_H = 74, 82               # ウォーターフォール（320×82・フッタの上まで）
# 音量キー（Fn＋A／S／D）。アプリを起動している間はランチャーが処理しないので、ランチャーと同じく
# pactl で既定の出力（スピーカー）の音量を変える（2026-12-07 実機で確認）。
VOL_KEYS = {115: ["set-sink-volume", "@DEFAULT_SINK@", "+5%"],    # KEY_VOLUMEUP
            114: ["set-sink-volume", "@DEFAULT_SINK@", "-5%"],    # KEY_VOLUMEDOWN
            113: ["set-sink-mute", "@DEFAULT_SINK@", "toggle"]}   # KEY_MUTE


def pactl(*args: str) -> str:
    env = dict(os.environ)
    env.setdefault("XDG_RUNTIME_DIR", "/run/user/%d" % os.getuid())
    try:
        return subprocess.run(["pactl", *args], capture_output=True, text=True, timeout=2, env=env).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def volume_label() -> str:
    """ミュート中も音量キーは値を変える（ミュートは Fn+A でだけ解除する・2026-12-07 総司様の判断）。
    変わった値がわかるよう、ミュート中は「MUTE 45%」と出す。"""
    m = re.search(r"(\d+)%", pactl("get-sink-volume", "@DEFAULT_SINK@"))
    vol = m.group(1) + "%" if m else "?"
    return ("MUTE " if "yes" in pactl("get-sink-mute", "@DEFAULT_SINK@") else "VOL ") + vol


HINTS = {
    "RX": "←→同調 ↑↓×10 B:バンド G:ゲイン Enter:受信 Tab:SCOPE",
    "SCOPE": "←→同調 ↑↓×10 B:バンド G:ゲイン W:幅 Tab:LIST",
    "LIST": "↑↓選択 ←→ページ Enter:受信 Esc:戻る Tab:RX",
}


def _colormap() -> np.ndarray:
    """0..255 → RGB（黒→紺→青→シアン→黄→赤）。uConsole 版と同じ。"""
    xs = [0.0, 0.2, 0.4, 0.6, 0.8, 1.0]
    v = np.linspace(0.0, 1.0, 256)
    cols = [np.interp(v, xs, c) for c in ([0, 0, 0, 0, 230, 255], [0, 0, 80, 220, 230, 40], [0, 100, 220, 220, 0, 0])]
    return np.stack(cols, axis=1).astype(np.uint8)


class SdrApp:
    def __init__(self, rx: radio.Receiver, enc=None, stations=None):
        self.rx = rx
        self.stations = stations if stations is not None else stationlist.StationList([])
        self.cursor = 0
        self.prev_view = "RX"                      # LIST を Esc で閉じたときに戻る画面
        self.enc = enc                             # CoreS3EncoderInput（無ければ None）
        self.view = "RX"
        self.wf = np.zeros((WF_H, radio.SPEC_COLS, 3), dtype=np.uint8)
        self.cmap = _colormap()
        self.seq = -1
        self.last_draw = 0.0
        self.vol_msg = ""
        self.vol_until = 0.0

    def set_view(self, view: str) -> None:
        if view == "LIST" and self.view != "LIST":      # 開いたら今の周波数に近い局へカーソルを置く
            self.cursor = self.stations.nearest(self.rx.freq_khz) if self.rx.band[4] == "am" else 0
            self.prev_view = self.view
        self.view = view

    def next_view(self) -> None:
        self.set_view(VIEWS[(VIEWS.index(self.view) + 1) % len(VIEWS)])

    def move_cursor(self, delta: int, wrap: bool = False) -> None:
        """wrap=True（1 局ずつ）は端で反対側へ回る。ページ送り（wrap=False）は端で止める。"""
        n = len(self.stations.entries)
        if n:
            c = self.cursor + delta
            self.cursor = c % n if wrap else max(0, min(n - 1, c))

    def select_station(self) -> None:
        """カーソルの局へバンドと周波数を合わせ、止まっていれば受信を始めて RX へ戻る。"""
        if not self.stations.entries:
            return
        e = self.stations.entries[self.cursor]
        self.rx.goto(e.band, e.freq_khz)
        if not self.rx.running:
            self.rx.start()
        self.view = "RX"

    def on_key(self, code: int, repeat: bool):
        r = self.rx
        if self.view == "LIST" and code in (KEY["up"], KEY["down"], KEY["left"], KEY["right"],
                                            KEY["enter"], KEY["esc"]):
            if code in (KEY["enter"], KEY["esc"]):
                if repeat:
                    return False
                if code == KEY["enter"]:
                    self.select_station()
                else:                              # 選局せずに開く前の画面へ
                    self.view = self.prev_view
            elif code in (KEY["up"], KEY["down"]):
                self.move_cursor(-1 if code == KEY["up"] else 1, wrap=True)
            else:
                self.move_cursor(-LIST_ROWS if code == KEY["left"] else LIST_ROWS)
            return True
        if code in VOL_KEYS:
            pactl(*VOL_KEYS[code])
            self.vol_msg, self.vol_until = volume_label(), time.time() + 1.5
        elif code in (KEY["left"], KEY["right"]):
            r.tune(1 if code == KEY["right"] else -1)
        elif code in (KEY["up"], KEY["down"]):
            r.tune(10 if code == KEY["up"] else -10)
        elif repeat:
            return False
        elif code == KEY["b"]:
            r.set_band(1)
        elif code == KEY["enter"]:
            r.toggle()
        elif code == KEY["w"]:
            r.toggle_span()
        elif code == KEY["g"]:
            r.cycle_gain()
        elif code == KEY["tab"]:
            self.next_view()
        elif code in (KEY["1"], KEY["2"], KEY["3"]):
            self.set_view({KEY["1"]: "RX", KEY["2"]: "SCOPE", KEY["3"]: "LIST"}[code])
        else:
            return False
        return True

    def on_encoder(self, inp: dict) -> bool:
        """Chain Encoder の入力（uConsole 版と同じ割り当て・回転 1 カウント=1 ステップ）。"""
        r = self.rx
        if self.view == "LIST":
            if inp["red_rot"]:
                self.move_cursor(inp["red_rot"], wrap=True)
            if inp["blue_rot"]:
                self.move_cursor(inp["blue_rot"] * LIST_ROWS)
            if inp["red_press"]:
                self.select_station()
            return any(inp.values())
        if inp["red_rot"]:
            r.tune(inp["red_rot"])
        if inp["blue_rot"]:
            r.set_band(inp["blue_rot"])
        for _ in range(inp["blue_press"]):
            r.toggle() if self.view == "RX" else r.toggle_span()
        for _ in range(inp["red_press"]):
            self.next_view()
        return any(inp.values())

    def tick(self) -> bool:
        r = self.rx
        enc_dirty = self.on_encoder(self.enc.drain_input()) if self.enc else False
        if r.spec_seq != self.seq:                 # 新しいスペクトラムが来たら WF に 1 行足す
            self.seq = r.spec_seq
            norm = np.clip((r.spectrum - radio.SPEC_DB_LO) / (radio.SPEC_DB_HI - radio.SPEC_DB_LO), 0, 1)
            self.wf[1:] = self.wf[:-1]
            self.wf[0] = self.cmap[(norm * 255).astype(np.uint8)]
        now = time.time()
        if self.vol_msg and now >= self.vol_until:
            self.vol_msg = ""
            return True
        if r.running and now - self.last_draw >= (0.1 if self.view == "SCOPE" else 0.25):
            return True
        return enc_dirty

    def close(self) -> None:
        if self.enc:
            self.enc.close()
        self.rx.close()

    # ---- 描画 ----
    def render(self) -> Image.Image:
        self.last_draw = time.time()
        r = self.rx
        img, d = new_canvas()
        header(d, "SDR 受信  %s" % self.view,                     # 右端は等幅英字のみ
               self.vol_msg or ("RX ON" if r.running else "RX OFF"))
        if self.view == "RX":
            self._render_rx(d)
        elif self.view == "SCOPE":
            self._render_scope(img, d)
        else:
            self._render_list(d)
        footer(d, HINTS[self.view])
        return img

    def _status(self, d, y: int) -> None:
        r = self.rx
        if r.error:
            d.text((8, y), r.error, font=font(12), fill=THEME["bad"])
        elif not r.running:
            d.text((8, y), "停止中（Enter で受信）", font=font(12), fill=THEME["dim"])

    def _render_rx(self, d) -> None:
        r = self.rx
        name, _f, mode, step = r.band[:4]
        d.text((8, 20), "%s   %s   step %d kHz" % (name, mode, step), font=font(13), fill=THEME["accent"])
        f = font(12, "mono")
        d.text((312 - text_w(f, r.gain_label()), 21), r.gain_label(), font=f, fill=THEME["fg"])
        d.text((8, 38), r.freq_label(), font=font(34, "bold"), fill=THEME["fg"])
        name = self.station_name()
        if name:
            f = font(13)
            d.text((8, 84), truncate(f, name, 304), font=f, fill=THEME["accent"])
        bx, by, bw, bh = 8, 104, 250, 14
        d.rectangle((bx, by, bx + bw, by + bh), outline=THEME["line"])
        lvl = max(0.0, min(1.0, r.level)) if r.running else 0.0
        if lvl > 0:
            col = THEME["good"] if lvl > 0.5 else THEME["warn"] if lvl > 0.2 else THEME["dim"]
            d.rectangle((bx + 1, by + 1, bx + 1 + int((bw - 2) * lvl), by + bh - 1), fill=col)
        d.text((bx + bw + 6, by - 1), "SIG", font=font(12), fill=THEME["dim"])
        if r.running:
            f = font(11, "mono")
            t = "IQ %.1f dB" % r.level_db
            if r.band[4] == "am":
                t += "   S/N %.0f dB" % r.snr_db
            d.text((8, 124), t, font=f, fill=THEME["dim"])
            if r.overload:                         # 入口の飽和（G でゲインを下げる目安）
                d.text((312 - text_w(f, "OVL"), 124), "OVL", font=f, fill=THEME["bad"])
        self._status(d, 136)

    def _render_scope(self, img, d) -> None:
        r = self.rx
        f = font(11, "mono")
        right = r.gain_label().replace("GAIN ", "G ") + "  " + r.span_label()
        rx0 = 316 - text_w(f, right)
        d.text((rx0, 18), right, font=f, fill=THEME["bad"] if r.overload else THEME["dim"])
        left = "%s %s" % (r.band[0], r.freq_label())
        name = self.station_name()
        f12 = font(12)
        d.text((6, 17), left, font=f12, fill=THEME["fg"])
        if name:
            x = 6 + text_w(f12, left) + 6
            d.text((x, 17), truncate(f12, name, rx0 - x - 6), font=f12, fill=THEME["accent"])
        if not r.running and self.seq <= 0:
            self._status(d, 60)
            return
        norm = np.clip((r.spectrum - radio.SPEC_DB_LO) / (radio.SPEC_DB_HI - radio.SPEC_DB_LO), 0, 1)
        base = SPEC_Y0 + SPEC_H
        d.line((0, base, 319, base), fill=THEME["line"])
        d.line((160, SPEC_Y0, 160, base), fill=(110, 90, 60))
        d.line([(i, int(base - v * SPEC_H)) for i, v in enumerate(norm[:320])], fill=THEME["accent"])
        img.paste(Image.fromarray(self.wf), (0, WF_Y))
        d.line((160, WF_Y, 160, WF_Y + WF_H - 1), fill=(110, 90, 60))
        if not r.running:
            self._status(d, SPEC_Y0)


    def station_name(self) -> str:
        r = self.rx
        return self.stations.name_at(r.freq_khz) if r.band[4] == "am" else ""

    def _render_list(self, d) -> None:
        st, r = self.stations, self.rx
        if not st.entries:
            d.text((8, 40), st.error or "局リストが空です", font=font(13), fill=THEME["bad"])
            return
        n = len(st.entries)
        top = max(0, min(self.cursor - LIST_ROWS // 2, n - LIST_ROWS))
        fm, fn = font(12, "mono"), font(12)
        for i in range(top, min(n, top + LIST_ROWS)):
            e = st.entries[i]
            y = LIST_Y0 + (i - top) * LIST_ROW
            sel = i == self.cursor
            if sel:
                d.rectangle((0, y - 1, 319, y + LIST_ROW - 2), fill=THEME["panel"])
            on = r.band[4] == "am" and r.freq_khz == e.freq_khz
            fq = "%5d" % e.freq_khz
            d.text((4, y), "▶" if sel else ("●" if on else " "), font=fn,
                   fill=THEME["accent"] if sel else THEME["good"])
            d.text((18, y), fq, font=fm, fill=THEME["fg"])
            bx = 18 + text_w(fm, fq) + 6
            d.text((bx, y), e.band, font=fm, fill=THEME["dim"])
            nx = bx + text_w(fm, "SW") + 8
            d.text((nx, y), truncate(fn, e.name, 316 - nx), font=fn,
                   fill=THEME["accent"] if sel else THEME["fg"])


def main() -> None:
    ap = argparse.ArgumentParser(description="App10 SDR receiver (CardputerZero)")
    ap.add_argument("--demo", action="store_true", help="疑似 IQ で動かす（PC での画面確認用・音は出さない）")
    ap.add_argument("--no-audio", action="store_true", help="音を出さない")
    ap.add_argument("--band", choices=[b[0] for b in radio.BANDS], default="FM", help="起動時のバンド")
    ap.add_argument("--view", choices=VIEWS, default="RX", help="起動時の画面")
    ap.add_argument("--no-encoder", action="store_true", help="CoreS3 の Chain Encoder を使わない")
    common_args(ap, "sdr")
    args = ap.parse_args()

    factory = radio.DemoSource if args.demo else rtl.RtlSdr
    rx = radio.Receiver(factory, audio=not (args.demo or args.no_audio))
    rx.set_band([b[0] for b in radio.BANDS].index(args.band))
    use_enc = CoreS3EncoderInput is not None and not (args.no_encoder or args.headless)
    app = SdrApp(rx, CoreS3EncoderInput().start() if use_enc else None, stationlist.load())
    app.set_view(args.view)
    if not args.demo and not rtl.lib_available():
        rx.error = "librtlsdr がありません（README 参照）"
    elif not args.demo and rtl.device_count() == 0:
        rx.error = "RTL-SDR が見つかりません（Enter で再試行）"
    else:
        rx.start()
    run(app, args)


if __name__ == "__main__":
    main()
