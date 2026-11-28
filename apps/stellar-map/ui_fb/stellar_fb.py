#!/usr/bin/env python3
"""App 16 星座盤 ― フレームバッファ直描画 UI（CardputerZero 実機用）。

CardputerZero の LCD は `/dev/fb0`（panel-mipi-dbi・320×170・RGB565）で、標準ランチャーや
標準アプリは SDL/Wayland を使わず**フレームバッファへ直接描画し、キーボードは evdev
（tca8418c）から直接読む**構成だった（2026-11-17 実機調査）。SDL2 版の `ui/`（uConsole で
検証）はそのままでは LCD に出ないため、同じ Scene JSON プロトコルを使う薄い UI をここに置く。

  sidecar/stellar_sidecar.py ── Scene JSON (JSON Lines) ──▶ 本スクリプト ──▶ /dev/fb0
           ▲                                                    │
           └────────── キー操作（enter/tab/up/down/esc を stdin へ）┘

描画は `tools/render_scene.py` の `render_scene()` を共用する（PC 検証と同じ絵になる）。
依存は工場出荷イメージに入っている Pillow と numpy のみ。`pi` ユーザー（video・input
グループ）で sudo なしに動く。

キー: Enter / Tab / ↑ / ↓（F / X の単独押しでも可）/ Esc はサイドカーへ送る。L / D / P / C はレイヤ切替、
      S はスクリーンショット、H はキー一覧と出典（H か Esc で閉じる）、Q は終了。

HDMI（App16 HDMI フルスクリーンモード）: `/sys/class/drm/card*-HDMI-A-*/status` を約 1 秒ごとに
確認し、接続されると vc4 の fbdev（`vc4drmfb`・CardputerZero では `/dev/fb1`・接続時に
カーネルが作る）へ詳細な全天図を描く。そのあいだ LCD は簡易ステータス（日時・観測地・方位）に
切り替える（リスト・拡大表示の操作中は LCD に通常の画面を出す）。外すと元に戻る。
HDMI 側は 1 枚の描画に約 0.7 秒かかるため、サイドカーが新しい HDMI 用 Scene を出したとき
（既定 30 秒ごと）だけ描き直す。`STELLAR_HDMI=0` で無効。

使い方:
  python3 stellar_fb.py                       # 終了は Q（またはランチャーの ESC 長押し）
  python3 stellar_fb.py --seconds 20 --restore --shot /tmp/shot.png   # 動作確認用
  python3 stellar_fb.py -- --lat 35.68 --lon 139.77                   # `--` 以降はサイドカーへ
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import select
import signal
import struct
import subprocess
import sys
import time

import numpy as np

_HERE = os.path.dirname(os.path.abspath(__file__))
_APP = os.path.dirname(_HERE)
sys.path.insert(0, os.path.join(_APP, "tools"))

from render_scene import (render_frame, render_hdmi, render_help,  # noqa: E402
                          render_scene, render_status)

FB_DEV = "/dev/fb0"
KBD_NAME = "tca8418c"
EV_KEY = 1
EV_FMT = "llHHi"                 # struct input_event（64bit: timeval 16B + type/code/value）
EV_SIZE = struct.calcsize(EV_FMT)

# Linux input keycode → サイドカーへ送るナビゲーション名
# F・X の単独押しも上下（fn＋F／fn＋X は矢印キー 103／108 として届く）
NAV_KEYS = {28: "enter", 15: "tab", 1: "esc", 103: "up", 108: "down", 33: "up", 45: "down"}
REPEAT_KEYS = (103, 108, 33, 45)     # 押し続けたときのリピートも送るキー
# Linux input keycode → UI 側で処理するレイヤ切替
KEY_L, KEY_D, KEY_P, KEY_C, KEY_S, KEY_Q, KEY_H = 38, 32, 25, 46, 31, 16, 35
KEY_ESC = 1


def find_keyboard(name: str = KBD_NAME) -> str | None:
    """/proc/bus/input/devices から名前で evdev ノードを探す。"""
    try:
        blocks = open("/proc/bus/input/devices", encoding="utf-8").read().split("\n\n")
    except OSError:
        return None
    for b in blocks:
        if f'Name="{name}"' in b:
            for tok in b.split():
                if tok.startswith("event"):
                    return "/dev/input/" + tok
    return None


def fb_geometry() -> tuple[int, int]:
    w, h = open("/sys/class/graphics/fb0/virtual_size").read().strip().split(",")
    bpp = int(open("/sys/class/graphics/fb0/bits_per_pixel").read())
    if bpp != 16:
        raise SystemExit(f"fb0 is {bpp}bpp; this UI supports RGB565 (16bpp) only")
    return int(w), int(h)


def to_rgb565(img) -> bytes:
    a = np.asarray(img.convert("RGB"), dtype=np.uint16)
    v = ((a[..., 0] >> 3) << 11) | ((a[..., 1] >> 2) << 5) | (a[..., 2] >> 3)
    return v.astype("<u2").tobytes()


HDMI_FB_NAME = "vc4drmfb"
HDMI_POLL = 1.0                  # HDMI の接続確認の間隔[秒]


def hdmi_connected() -> bool:
    for p in glob.glob("/sys/class/drm/card*-HDMI-A-*/status"):
        try:
            if open(p).read().strip() == "connected":
                return True
        except OSError:
            pass
    return False


def find_hdmi_fb():
    """vc4 の fbdev を探す → (dev, w, h, bpp, stride)。無ければ None。"""
    for d in sorted(glob.glob("/sys/class/graphics/fb[0-9]*")):
        try:
            if open(os.path.join(d, "name")).read().strip() != HDMI_FB_NAME:
                continue
            w, h = open(os.path.join(d, "virtual_size")).read().strip().split(",")
            bpp = int(open(os.path.join(d, "bits_per_pixel")).read())
            stride = int(open(os.path.join(d, "stride")).read())
        except (OSError, ValueError):
            continue
        dev = "/dev/" + os.path.basename(d)
        if bpp in (16, 32) and os.path.exists(dev):
            return dev, int(w), int(h), bpp, stride
    return None


def to_fb_bytes(img, bpp: int, stride: int) -> bytes:
    """PIL 画像 → fbdev の 1 画面分（RGB565 または XRGB8888・行末の余りも埋める）。"""
    if bpp == 16:
        raw = np.frombuffer(to_rgb565(img), dtype=np.uint8).reshape(img.height, img.width * 2)
    else:
        a = np.asarray(img.convert("RGB"), dtype=np.uint8)
        x = np.empty((img.height, img.width, 4), dtype=np.uint8)
        x[..., 0], x[..., 1], x[..., 2], x[..., 3] = a[..., 2], a[..., 1], a[..., 0], 255
        raw = x.reshape(img.height, img.width * 4)
    if raw.shape[1] < stride:
        raw = np.pad(raw, ((0, 0), (0, stride - raw.shape[1])))
    return raw.tobytes()


def hdmi_mode():
    """HDMI の推奨解像度 (w, h)（`modes` の先頭行）。読めなければ None。"""
    for p in sorted(glob.glob("/sys/class/drm/card*-HDMI-A-*/modes")):
        try:
            first = open(p).readline().strip()          # 例 "1920x1080"
            w, h = first.rstrip("i").split("x")
            return int(w), int(h)
        except (OSError, ValueError):
            continue
    return None


def wayland_socket():
    """デスクトップ（Wayland コンポジタ）のソケット → (XDG_RUNTIME_DIR, 名前)。無ければ None。"""
    rt = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
    names = [os.environ["WAYLAND_DISPLAY"]] if os.environ.get("WAYLAND_DISPLAY") else []
    names += ["wayland-0", "wayland-1"]
    for n in names:
        if os.path.exists(os.path.join(rt, n)):
            return rt, n
    return None


class HdmiWindowOut:
    """デスクトップ上の全画面ウィンドウ（`hdmi_window.py` を子プロセスで起動）。

    工場出荷イメージは HDMI 側でデスクトップ（labwc）が動いており、fb1 へ書いても出ないため
    こちらが既定。描画も子プロセスで行うので LCD 側の応答が鈍らない。
    """

    kind = "window"

    def __init__(self, size, sock):
        self.w, self.h = size
        env = dict(os.environ, XDG_RUNTIME_DIR=sock[0], WAYLAND_DISPLAY=sock[1],
                   GDK_BACKEND="wayland", NO_AT_BRIDGE="1")
        self.proc = subprocess.Popen([sys.executable, os.path.join(_HERE, "hdmi_window.py")],
                                     stdin=subprocess.PIPE, env=env)

    def alive(self) -> bool:
        return self.proc.poll() is None

    def send(self, scene: dict) -> None:
        self.proc.stdin.write((json.dumps(scene, separators=(",", ":")) + "\n").encode())
        self.proc.stdin.flush()

    def close(self) -> None:
        try:
            self.proc.stdin.close()
            self.proc.wait(timeout=3)
        except Exception:  # noqa: BLE001
            self.proc.kill()


class HdmiOut:
    """HDMI 側のフレームバッファ（デスクトップが動いていない場合）。

    開いた時の内容を覚えておき、閉じる時に戻す。描画はこのプロセスで行う（約 0.5 秒）。
    """

    kind = "fb"

    def __init__(self, info):
        self.dev, self.w, self.h, self.bpp, self.stride = info
        self.fh = open(self.dev, "r+b", buffering=0)
        self.saved = self.fh.read(self.stride * self.h)

    def alive(self) -> bool:
        return True

    def send(self, scene: dict) -> None:
        img = render_frame(scene, (self.w, self.h))
        if img.size != (self.w, self.h):
            img = img.resize((self.w, self.h))
        self.fh.seek(0)
        self.fh.write(to_fb_bytes(img, self.bpp, self.stride))

    def close(self) -> None:
        try:
            self.fh.seek(0)
            self.fh.write(self.saved)
        except OSError:
            pass                                  # 抜かれてデバイスが無くなった場合
        try:
            self.fh.close()
        except OSError:
            pass


def apply_layers(scene: dict, show: dict) -> dict:
    """レイヤ切替を Scene に反映（MAP モードのみ。LIST/ZOOM はサイドカーの出力どおり）。"""
    if scene.get("meta", {}).get("mode", "MAP") != "MAP":
        return scene
    s = dict(scene)
    if not show["lines"]:
        s["lines"] = []
    if not show["dso"]:
        s["dso"] = []
    if not show["labels"]:
        s["labels"] = []
    if not show["cnames"]:
        s["cnames"] = []
    return s


def main() -> None:
    ap = argparse.ArgumentParser(description="Stellar Map framebuffer UI (CardputerZero)")
    ap.add_argument("--sidecar", default=os.environ.get(
        "STELLAR_SIDECAR", os.path.join(_APP, "sidecar", "stellar_sidecar.py")))
    ap.add_argument("--interval", type=float, default=0.5, help="サイドカーのフレーム間隔[秒]")
    ap.add_argument("--seconds", type=float, default=0.0, help="指定秒数で自動終了（0=無期限）")
    ap.add_argument("--restore", action="store_true", help="終了時に起動前の画面内容へ戻す")
    ap.add_argument("--shot", default=None, help="終了時に最後のフレームを PNG 保存")
    ap.add_argument("--shots-dir", default=os.environ.get(
        "STELLAR_SHOTS_DIR", os.path.expanduser("~/stellar_shots")))
    ap.add_argument("rest", nargs=argparse.REMAINDER, help="`--` 以降はサイドカーへ渡す")
    args = ap.parse_args()
    extra = [a for a in args.rest if a != "--"]

    w, h = fb_geometry()
    fb = open(FB_DEV, "r+b", buffering=0)
    saved = fb.read(w * h * 2) if args.restore else None

    # 惑星・月はサイドカー側で計算方法を選ぶ（Skyfield が無ければ軽量計算 ephem_lite）。
    cmd = [sys.executable, args.sidecar, "--interval", str(args.interval)] + extra
    side = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    os.set_blocking(side.stdout.fileno(), False)

    kpath = find_keyboard()
    kfd = os.open(kpath, os.O_RDONLY | os.O_NONBLOCK) if kpath else None

    stop = {"flag": False}
    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(sig, lambda *_: stop.__setitem__("flag", True))

    show = {"lines": True, "dso": True, "labels": True, "cnames": False}
    help_on = False
    buf = b""
    scene = None
    img = None
    dirty = False
    frames = 0
    t_end = time.time() + args.seconds if args.seconds > 0 else None
    use_hdmi = os.environ.get("STELLAR_HDMI", "1") != "0"
    hdmi = None              # HdmiWindowOut / HdmiOut（HDMI 出力中のみ）
    hscene = None            # 最新の HDMI 用 Scene
    hdirty = False
    hframes = 0
    t_hpoll = 0.0
    hdmi_failed = False
    t_start = time.monotonic()
    last_map = None          # 最後の全天図モードの LCD 用 Scene
    hlast = None             # HDMI へ最後に送ったリスト・拡大の Scene（JSON）

    def nav(name: str) -> None:
        try:
            side.stdin.write((name + "\n").encode())
            side.stdin.flush()
        except (BrokenPipeError, OSError):
            pass

    def hdmi_start():
        """デスクトップがあれば全画面ウィンドウ、無ければ fb1 へ直接描く。"""
        sock = wayland_socket()
        size = hdmi_mode()
        if sock is not None and size is not None:
            return HdmiWindowOut(size, sock)
        info = find_hdmi_fb()
        return HdmiOut(info) if info is not None else None

    def hdmi_stop() -> None:
        nonlocal hdmi, hscene, dirty, hlast
        if hdmi is not None:
            nav("hdmi off")
            hdmi.close()
            print("hdmi: off", file=sys.stderr)
        hdmi, hscene, dirty, hlast = None, None, True, None

    try:
        while not stop["flag"]:
            if t_end and time.time() >= t_end:
                break
            if side.poll() is not None:
                print("sidecar exited:", side.returncode, file=sys.stderr)
                break

            # HDMI の抜き差しを確認（sysfs の読み取りだけなので軽い）
            if use_hdmi and time.monotonic() - t_hpoll >= HDMI_POLL:
                t_hpoll = time.monotonic()
                conn = hdmi_connected()
                if conn and hdmi is None and not hdmi_failed:
                    try:
                        hdmi = hdmi_start()
                    except OSError as ex:
                        print(f"hdmi: start failed {ex}", file=sys.stderr)
                        hdmi = None
                    if hdmi is not None:
                        nav(f"hdmi on {hdmi.w} {hdmi.h}")
                        dirty = True
                        print(f"hdmi: on ({hdmi.kind}) {hdmi.w}x{hdmi.h}", file=sys.stderr)
                elif not conn:
                    hdmi_failed = False                   # 挿し直したら再挑戦する
                    if hdmi is not None:
                        hdmi_stop()
                elif hdmi is not None and not hdmi.alive():
                    print("hdmi: window exited", file=sys.stderr)
                    hdmi_stop()
                    hdmi_failed = True                    # 抜き差しまで再起動しない

            fds = [side.stdout] + ([kfd] if kfd is not None else [])
            ready, _, _ = select.select(fds, [], [], 0.2)

            if side.stdout in ready:
                chunk = side.stdout.read()
                if chunk:
                    buf += chunk
                    *lines, buf = buf.split(b"\n")
                    for ln in lines:                          # 種類ごとに最新だけ残す
                        try:
                            row = json.loads(ln)
                        except json.JSONDecodeError:
                            continue
                        if row.get("kind") == "hdmi":
                            if hdmi is not None:
                                hscene, hdirty = row, True
                        else:
                            scene, dirty = row, True

            if kfd is not None and kfd in ready:
                try:
                    data = os.read(kfd, EV_SIZE * 32)
                except BlockingIOError:
                    data = b""
                for off in range(0, len(data) - EV_SIZE + 1, EV_SIZE):
                    _s, _u, etype, code, value = struct.unpack_from(EV_FMT, data, off)
                    if etype != EV_KEY or value == 0:
                        continue                              # 押下(1)とリピート(2)のみ
                    if help_on and code == KEY_ESC and value == 1:
                        help_on, dirty = False, True          # ヘルプを閉じるだけ（戻る操作はしない）
                        continue
                    if code in NAV_KEYS:
                        if os.environ.get("STELLAR_DEBUG"):
                            print(f"nav {NAV_KEYS[code]} value={value}", file=sys.stderr)
                        if value == 1 or code in REPEAT_KEYS:
                            nav(NAV_KEYS[code])
                    elif value == 1:
                        if os.environ.get("STELLAR_DEBUG"):
                            print(f"key code={code}", file=sys.stderr)
                        layer = {KEY_L: "lines", KEY_D: "dso", KEY_P: "labels",
                                 KEY_C: "cnames"}.get(code)
                        if layer:
                            show[layer] = not show[layer]
                            dirty = True
                            hdirty = hscene is not None
                        elif code == KEY_H:
                            help_on, dirty = not help_on, True
                        elif code == KEY_S and img is not None:
                            os.makedirs(args.shots_dir, exist_ok=True)
                            stamp = int(time.time())
                            img.save(os.path.join(args.shots_dir, f"stellar_{stamp}.png"))
                            if hscene is not None:
                                render_hdmi(dict(apply_layers(hscene, show),
                                                 ui={"show": dict(show)})).save(
                                    os.path.join(args.shots_dir, f"stellar_{stamp}_hdmi.png"))
                        elif code == KEY_Q:
                            stop["flag"] = True

            mode = scene.get("meta", {}).get("mode", "MAP") if scene is not None else "MAP"
            if dirty and scene is not None:
                if mode == "MAP":
                    last_map = scene                  # 簡易ステータス用（方位・月などは MAP の meta にある）
                # HDMI 出力中は LCD を簡易ステータスに。キー一覧・リスト・拡大の画面は HDMI 側に出す
                if hdmi is not None:
                    img = render_status(last_map or scene, (hdmi.w, hdmi.h),
                                        mode="HELP" if help_on else mode)
                    if help_on or mode != "MAP":
                        msg = ({"kind": "help", "show": dict(show)} if help_on
                               else {"kind": "lcd", "scene": scene})
                        key = json.dumps(msg, sort_keys=True)
                        if key != hlast:              # 変化したときだけ送る（拡大中は方位で変わる）
                            try:
                                hdmi.send(msg)
                                hlast = key
                            except OSError as ex:
                                print(f"hdmi: write failed {ex}", file=sys.stderr)
                                hdmi_stop()
                                hdmi_failed = True
                    elif hlast is not None:           # 全天図へ戻った → 詳細な全天図を描き直す
                        hlast, hdirty = None, hscene is not None
                elif help_on:
                    img = render_help(show)
                else:
                    img = render_scene(apply_layers(scene, show))
                if img.size != (w, h):
                    img = img.resize((w, h))
                fb.seek(0)
                fb.write(to_rgb565(img))
                frames += 1
                if frames == 1 and os.environ.get("STELLAR_DEBUG"):
                    print(f"lcd: first frame {time.monotonic() - t_start:.1f}s after start",
                          file=sys.stderr)
                dirty = False

            if (hdirty and hdmi is not None and hscene is not None and mode == "MAP"
                    and not help_on):
                t0 = time.monotonic()
                try:
                    hdmi.send(dict(apply_layers(hscene, show), ui={"show": dict(show)}))
                    hframes += 1
                    if os.environ.get("STELLAR_DEBUG"):
                        print(f"hdmi frame {time.monotonic() - t0:.2f}s "
                              f"(t={time.monotonic() - t_start:.1f}s)", file=sys.stderr)
                except OSError as ex:                 # 抜かれて fb が消えた・ウィンドウ終了等
                    print(f"hdmi: write failed {ex}", file=sys.stderr)
                    hdmi_stop()
                    hdmi_failed = True
                hdirty = False
    finally:
        if hdmi is not None:
            hdmi.close()
        try:
            side.terminate()
            side.wait(timeout=3)
        except Exception:  # noqa: BLE001
            side.kill()
        if kfd is not None:
            os.close(kfd)
        if args.shot and img is not None:
            img.save(args.shot)
        if saved is not None:
            fb.seek(0)
            fb.write(saved)
        fb.close()
        print(f"frames drawn: {frames} (hdmi {hframes})", file=sys.stderr)


if __name__ == "__main__":
    main()
