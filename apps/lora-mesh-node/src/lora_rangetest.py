#!/usr/bin/env python3
"""App02 LoRa レンジテスト（CardputerZero・320×170 フレームバッファ UI）。

固定点に置いた C6L（Nostos ビーコン・固定点モードで 10 秒ごとに送信）の電波を、Cap LoRa-1262 の
SX1262 で受け、同じ Cap の GPS で自分の位置を取って、受信ごとに距離・RSSI・SNR・到達率を表示・記録する。
受信のみで、電波の送信はしない。

記録は ~/lora_rangetest/rt_<日時>.csv（受信）と .gpx（自分の軌跡）。起動と同時に記録を始める。
解析: python tools/rangetest_analyze.py --csv rt_….csv --gpx rt_….gpx --interval 10
⚠️ 記録には送信側（C6L）の座標が入る。リポジトリや公開物に載せない。

キー: Q 2 回で終了 / S 画面保存 / B 画面の明るさ（明→暗→消）

使い方:
  python3 lora_rangetest.py                    # 実機（ランチャーから起動）
  python3 lora_rangetest.py --demo --headless --script "12 shot /tmp/a.png; 13 quit"
"""
from __future__ import annotations

import argparse
import math
import os
import sys
import time

_HERE = os.path.dirname(os.path.abspath(__file__))
for p in (os.path.join(_HERE, "..", "..", "..", "shared"), os.path.join(_HERE, "..", "shared")):
    if os.path.isdir(p):
        sys.path.insert(0, os.path.abspath(p))
sys.path.insert(0, _HERE)

from fb_ui import KEY, THEME, common_args, font, footer, new_canvas, run, text_w  # noqa: E402
from rangetest import FRAME, FLAG_FIX, Session, crc8  # noqa: E402

BACKLIGHT = "/sys/class/backlight/backlight"
INTERVAL = 10.0                         # C6L 固定点モードの送信間隔（秒）


def battery() -> tuple[int | None, str]:
    base = "/sys/class/power_supply"
    try:
        for n in os.listdir(base):
            d = os.path.join(base, n)
            if open(os.path.join(d, "type")).read().strip() == "Battery":
                return int(open(os.path.join(d, "capacity")).read()), open(os.path.join(d, "status")).read().strip()
    except (OSError, ValueError):
        pass
    return None, ""


class Backlight:
    LEVELS = (1.0, 0.15, 0.0)

    def __init__(self, enabled: bool):
        self.path = os.path.join(BACKLIGHT, "brightness") if enabled else None
        self.level, self.orig, self.max = 0, None, 100
        if self.path:
            try:
                self.orig = int(open(self.path).read())
                self.max = int(open(os.path.join(BACKLIGHT, "max_brightness")).read())
            except (OSError, ValueError):
                self.path = None

    def set(self, level: int) -> None:
        self.level = level % len(self.LEVELS)
        if self.path:
            try:
                with open(self.path, "w") as f:
                    f.write(str(round(self.max * self.LEVELS[self.level])))
            except OSError:
                pass

    @property
    def off(self) -> bool:
        return self.LEVELS[self.level] == 0.0

    def restore(self) -> None:
        if self.path and self.orig is not None:
            try:
                with open(self.path, "w") as f:
                    f.write(str(self.orig))
            except OSError:
                pass


# ---------------------------------------------------------------- デモ（PC での画面確認用）
class DemoWorld:
    """架空の固定点（北緯 35 度・東経 135 度）から北東へ歩いて遠ざかる。4 倍速。"""

    def __init__(self):
        self.t0 = time.monotonic()
        self.next_tx = 2.0
        self.seq = 0

    def _t(self) -> float:
        return (time.monotonic() - self.t0) * 4

    def me(self) -> dict:
        d = 20 + self._t() * 1.4                         # 時速 5km 前後
        return {"state": "fix", "lat": 35.0 + d * 0.7 / 111320, "lon": 135.0 + d * 0.7 / 91290,
                "alt": 30.0, "sats": 9, "mode": 3}

    def poll(self):
        if self._t() < self.next_tx:
            return None
        self.next_tx += INTERVAL
        self.seq = (self.seq + 1) % 256
        if self.seq % 7 == 0:                            # ときどき取りこぼす
            return None
        d = 20 + self._t() * 1.4
        rssi = -40 - 25 * math.log10(max(d, 1))
        frame = FRAME.pack(1, FLAG_FIX, self.seq, 350000000, 1350000000, 0, 0)
        return frame[:15] + bytes([crc8(frame[:15])]), rssi, (rssi + 118) / 2.5, True

    def rssi(self) -> float:
        return -95.0

    def snapshot(self) -> dict:
        return self.me()

    def close(self) -> None:
        pass


# ---------------------------------------------------------------- 画面
def fmt_dist(m: float | None) -> str:
    if m is None:
        return "—"
    return f"{m / 1000:.2f} km" if m >= 1000 else f"{m:.0f} m"


class RangeTestApp:
    def __init__(self, radio, gnss, session: Session, backlight: Backlight):
        self.radio, self.gnss, self.s, self.bl = radio, gnss, session, backlight
        self.noise = None
        self.t_noise = self.t_draw = self.t_bat = 0.0
        self.bat = (None, "")
        self.quit_until = 0.0
        self.msg, self.msg_until = "", 0.0
        self.error = None

    def me(self) -> dict | None:
        snap = self.gnss.snapshot() if self.gnss else {}
        return snap if snap.get("state") == "fix" and snap.get("lat") is not None else None

    def on_key(self, code: int, repeat: bool):
        if self.bl.off:
            if not repeat:
                self.bl.set(0)
            return True
        if code == KEY["b"] and not repeat:
            self.bl.set(self.bl.level + 1)
            return True
        return False

    def want_quit(self) -> bool:
        if time.time() < self.quit_until:
            return True
        self.quit_until = time.time() + 3
        self.msg, self.msg_until = "記録中です。もう一度 Q で保存して終了", time.time() + 3
        return False

    def tick(self) -> bool:
        now = time.time()
        dirty = False
        me = self.me()
        try:
            pkt = self.radio.poll()
            if pkt:
                self.s.on_packet(*pkt, me=me)
                dirty = True
            elif now - self.t_noise >= 1.0:
                self.t_noise = now
                self.noise = self.radio.rssi()
        except Exception as ex:  # noqa: BLE001 — 無線の異常は画面に出して続ける
            self.error = str(ex)
        if me:
            self.s.on_position(me)
        if now - self.t_bat > 30:
            self.bat, self.t_bat = battery(), now
        if now - self.t_draw >= 1.0:
            self.t_draw = now
            dirty = True
        return dirty and not self.bl.off

    def close(self) -> None:
        if self.gnss:
            self.gnss.close()                     # 5V は GPS → 無線の順に戻す
        self.radio.close()
        self.s.close()
        self.bl.restore()
        print(f"saved {self.s.base}.csv / .gpx", file=sys.stderr)

    def render(self):
        img, d = new_canvas()
        me = self.me()
        last = self.s.last
        # 見出し
        d.rectangle((0, 0, 320, 15), fill=THEME["panel"])
        d.text((4, 1), "LoRa レンジテスト", font=font(12, "bold"), fill=THEME["accent"])
        cap, st = self.bat
        right = time.strftime("%H:%M")
        if cap is not None:
            right = f"{'+' if st == 'Charging' else ''}{cap}%  " + right
        fm = font(11, "mono")
        d.text((316 - text_w(fm, right), 2), right, font=fm, fill=THEME["dim"])

        # 左: 送信側までの距離（いまの位置で計算）と、直近の受信の強さ
        dist = self.s.distance_now(me)
        d.text((8, 18), "送信側まで", font=font(11), fill=THEME["dim"])
        d.text((8, 30), fmt_dist(dist), font=font(30, "bold"), fill=THEME["fg"])
        age = time.time() - last["t"] if last else None
        if age is None:
            col = THEME["dim"]
        else:
            col = THEME["good"] if age < INTERVAL * 1.5 else THEME["warn"] if age < INTERVAL * 3.5 else THEME["bad"]
        rssi = f"{last['rssi']:.0f}" if last else "—"
        d.text((8, 72), rssi, font=font(30, "bold"), fill=col)
        d.text((10 + text_w(font(30, "bold"), rssi), 88), "dBm", font=font(12), fill=THEME["dim"])
        d.text((8, 112), f"SNR {last['snr']:+.1f} dB" if last else "SNR —", font=font(13, "bold"),
               fill=THEME["fg"])

        # 右: 数値の一覧
        sq = self.s.seq
        rate = f"{sq.received}/{sq.expected}  {100 * sq.received / sq.expected:.0f}%" if sq.expected else "—"
        rows = [("最終受信", "—" if age is None else f"{age:.0f} 秒前  #{last['seq']}"),
                ("到達率", rate),
                ("最遠受信", fmt_dist(self.s.best_dist)),
                ("雑音", "—" if self.noise is None else f"{self.noise:.0f} dBm"),
                ("CRC 誤り", str(self.s.bad))]
        fl, fv = font(11), font(12, "bold")
        y = 20
        for k, v in rows:
            d.text((170, y + 1), k, font=fl, fill=THEME["dim"])
            d.text((316 - text_w(fv, v), y), v, font=fv, fill=THEME["fg"])
            y += 19
        d.line((162, 20, 162, 130), fill=THEME["line"])

        # 状態の行
        snap = self.gnss.snapshot() if self.gnss else {}
        y = 138
        if snap.get("state") == "fix":
            badge, bc = "GPS 測位", THEME["good"]
        elif snap.get("state") == "nodata":
            badge, bc = "GPS 応答なし", THEME["bad"]
        else:
            badge, bc = "GPS 未測位", THEME["warn"]
        fs = font(11)
        w = text_w(fs, badge) + 8
        d.rounded_rectangle((4, y, 4 + w, y + 14), radius=3, fill=bc)
        d.text((8, y), badge, font=fs, fill=THEME["bg"])
        tx = "送信側の位置 " + ("あり" if self.s.tx_pos else "なし")
        d.text((w + 10, y), tx, font=fs, fill=THEME["fg"] if self.s.tx_pos else THEME["warn"])
        if self.error:
            d.text((200, y), "無線エラー", font=fs, fill=THEME["bad"])

        if time.time() < self.msg_until:
            hint = self.msg
        else:
            hint = f"記録 {os.path.basename(self.s.base)}  Q×2 終了  B 明るさ  S 画面保存"
        footer(d, hint)
        return img


def main() -> None:
    ap = argparse.ArgumentParser(description="App02 LoRa range test receiver (CardputerZero)")
    ap.add_argument("--log-dir", default=os.path.expanduser("~/lora_rangetest"))
    ap.add_argument("--demo", action="store_true", help="架空のデータで動かす（PC での画面確認用）")
    common_args(ap, "lora_rangetest")
    args = ap.parse_args()

    if args.demo:
        radio = gnss = DemoWorld()
    else:
        from gnss_at6668 import EXT_5V, GnssReader
        from sx1262 import Sx1262Rx
        radio = Sx1262Rx()
        try:
            radio.open()                               # 先に 5V を入れる（戻すのは最後）
        except Exception:
            radio.close()                              # 5V を元に戻してから落ちる
            raise
        gnss = GnssReader(power_path=EXT_5V).start()
    app = RangeTestApp(radio, gnss, Session(args.log_dir), Backlight(enabled=not args.headless))
    run(app, args)


if __name__ == "__main__":
    main()
