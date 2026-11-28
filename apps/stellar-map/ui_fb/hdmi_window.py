#!/usr/bin/env python3
"""App 16 星座盤 ― HDMI 用の全画面ウィンドウ（デスクトップ上に表示）。

CardputerZero の工場出荷イメージでは HDMI 側で Raspberry Pi OS のデスクトップ（lightdm →
labwc・Wayland）が常に動いており、HDMI（`/dev/dri/card0`）を握っている。このため vc4 の
fbdev（`/dev/fb1`）へ書いても画面に出ない（2026-11-28 実機で確認）。そこでデスクトップの上に
全画面ウィンドウを開いて描く。

`stellar_fb.py` が HDMI の接続を検出すると本スクリプトを子プロセスで起動し、HDMI 用 Scene
（`kind: "hdmi"`）を JSON 1 行ずつ stdin へ送る。描画は `tools/render_scene.render_hdmi()`。
依存は工場出荷イメージにある GTK3（python3-gi）・Pillow・numpy のみ。

終了: stdin が閉じられる（親の終了）か SIGTERM。ウィンドウ上のキー入力は使わない
（キーボードは親が evdev から直接読む）。

単体の確認:
  python3 sidecar/stellar_sidecar.py --hdmi 1920x1080 --gnss off | grep '"kind":"hdmi"' \\
    | WAYLAND_DISPLAY=wayland-0 python3 ui_fb/hdmi_window.py
"""
from __future__ import annotations

import json
import os
import signal
import sys

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("GdkPixbuf", "2.0")
from gi.repository import GdkPixbuf, GLib, Gdk, Gtk  # noqa: E402

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(_HERE), "tools"))

from render_scene import render_frame  # noqa: E402


class HdmiWindow:
    def __init__(self):
        self.win = Gtk.Window(title="Stellar Map")
        css = Gtk.CssProvider()
        css.load_from_data(b"window { background-color: #000000; }")
        Gtk.StyleContext.add_provider_for_screen(
            Gdk.Screen.get_default(), css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        self.img = Gtk.Image()
        self.win.add(self.img)
        self.win.connect("destroy", lambda *_: Gtk.main_quit())
        self.win.connect("realize", self._hide_cursor)
        self.buf = b""
        self.last = None            # 最後に受け取ったメッセージ（大きさが変わったら描き直す）
        self.size = None            # show_all() の中で size-allocate が来るので先に用意する
        self.win.connect("size-allocate", self._on_size)
        self.win.fullscreen()
        self.win.show_all()
        ch = GLib.IOChannel.unix_new(sys.stdin.fileno())
        GLib.io_add_watch(ch, GLib.PRIORITY_DEFAULT, GLib.IO_IN | GLib.IO_HUP, self._on_input)
        os.set_blocking(sys.stdin.fileno(), False)

    def _hide_cursor(self, w):
        disp = w.get_display()
        w.get_window().set_cursor(Gdk.Cursor.new_for_display(disp, Gdk.CursorType.BLANK_CURSOR))

    def _on_input(self, _src, cond):
        try:
            chunk = os.read(sys.stdin.fileno(), 1 << 20)
        except BlockingIOError:
            return True
        if not chunk:                       # 親が閉じた
            Gtk.main_quit()
            return False
        self.buf += chunk
        *lines, self.buf = self.buf.split(b"\n")
        if lines:
            try:
                self.show(json.loads(lines[-1]))   # 最新の 1 枚だけ描く
            except (json.JSONDecodeError, KeyError) as ex:
                print(f"hdmi_window: bad scene {ex}", file=sys.stderr)
        return True

    def _on_size(self, _w, alloc):
        # 全画面になる前に届いた絵は小さく描かれているため、大きさが決まったら描き直す
        size = (alloc.width, alloc.height)
        if size != self.size:
            self.size = size
            if self.last is not None:
                GLib.idle_add(self._redraw)

    def _redraw(self):
        if self.last is not None:
            self.show(self.last)
        return False

    def show(self, msg: dict) -> None:
        self.last = msg
        size = self.size if self.size and self.size[0] >= 640 else None
        im = render_frame(msg, size)
        if size and im.size != size:                     # 実際の画面に合わせる
            im = im.resize(size)
        data = GLib.Bytes.new(im.tobytes())
        pb = GdkPixbuf.Pixbuf.new_from_bytes(data, GdkPixbuf.Colorspace.RGB, False, 8,
                                             im.width, im.height, im.width * 3)
        self.img.set_from_pixbuf(pb)


def main() -> None:
    GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGTERM, Gtk.main_quit)
    GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGINT, Gtk.main_quit)
    HdmiWindow()
    Gtk.main()


if __name__ == "__main__":
    main()
