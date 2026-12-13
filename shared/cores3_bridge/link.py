"""CoreS3 のフレームを USB か BLE のどちらかで受け続ける受信口（背景スレッド）。

CoreS3 フロントエンド（FW 0.9.0-ble 以降）は、同じ JSON 行を USB CDC と BLE（Nordic UART Service の
TX 通知・名前 ``CZ-FRONT``）の両方に送る。ここでは 1 本のスレッドでどちらか一方を読む。

    link = CoreS3Link(mode="auto").start()
    for ts, frame in link.drain():      # 前回から届いた (time.time(), Frame)
        ...
    link.status()   # {"state", "transport", "detail", "error", "frames"}
    link.send("avg 64")                 # CoreS3 への 1 行の指示（FW 0.10.0〜。つながっていなければ False）
    for log in link.drain_logs():       # {"log": ...} の行（指示の結果・突入電流の波形など）
        ...
    link.close()

mode:
    auto  USB（/dev/ttyACM*）があれば USB、無ければ BLE。BLE で受けている間に USB が現れたら USB へ移る
    usb   USB だけ
    ble   BLE だけ（USB がつながっていても読まない）

state: off=停止 / wait=接続待ち / ok=受信中 / error=つながっているがデータが来ない / nodata=受信部を使えない（停止）

⚠️ CoreS3 を CardputerZero の USB につないでいる間は BLE が不安定だった（HANDOFF §9.1・原因は未確認）。
   このため両方を同時には読まない。
⚠️ 1 つの CoreS3 を読むのは 1 つの受信口だけにする。INA226・NCIR・エンコーダの値は、同じ Frame から取り出す。

BLE には python3-bleak、USB には python3-serial が要る。無いほうの経路は使わないだけで、動作は続ける。
"""
from __future__ import annotations

import asyncio
import glob
import importlib.util
import threading
import time
from collections import deque
from typing import Optional

from .models import Frame, LogLine
from .parse import parse_line

BLE_NAME = "CZ-FRONT"
NUS_TX = "6e400003-b5a3-f393-e0a9-e50e24dcca9e"
NUS_RX = "6e400002-b5a3-f393-e0a9-e50e24dcca9e"      # CoreS3 への指示（FW 0.10.0〜）
LOG_KINDS = ("cap", "cmd")                           # 取っておく {"log": ...} の種類（ほかは配線確認用で捨てる）
MODES = ("auto", "usb", "ble")


def find_usb_port() -> Optional[str]:
    """`/dev/ttyACM*` の先頭を返す（無ければ None）。"""
    hits = sorted(glob.glob("/dev/ttyACM*"))
    return hits[0] if hits else None


def have_module(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):
        return False


def choose_transport(mode: str, usb_port: Optional[str], have_serial: bool = True,
                     have_bleak: bool = True) -> Optional[str]:
    """今つなぐ経路を決める。"usb"・"ble"・None（今は何もつなげない）を返す。"""
    usb_ok = bool(usb_port) and have_serial
    if mode == "usb":
        return "usb" if usb_ok else None
    if mode == "ble":
        return "ble" if have_bleak else None
    if usb_ok:
        return "usb"
    return "ble" if have_bleak else None


class LineAssembler:
    """BLE の通知（MTU ごとに分かれて届く）を行に組み立てる。"""

    def __init__(self, limit: int = 4096):
        self._buf = bytearray()
        self._limit = limit

    def feed(self, data: bytes) -> list[str]:
        self._buf += data
        out = []
        while True:
            i = self._buf.find(b"\n")
            if i < 0:
                break
            out.append(self._buf[:i].decode("utf-8", "replace").strip())
            del self._buf[:i + 1]
        if len(self._buf) > self._limit:          # 改行が来ないまま溜まり続けたら捨てる
            self._buf.clear()
        return out

    def reset(self) -> None:
        self._buf.clear()


class CoreS3Link:
    """CoreS3 のフレームを USB か BLE で受ける。切れたら自動でつなぎ直す。"""

    def __init__(self, mode: str = "auto", port: Optional[str] = None, retry: float = 3.0,
                 frame_timeout: float = 3.0, ble_name: str = BLE_NAME, scan_timeout: float = 4.0):
        if mode not in MODES:
            raise ValueError(f"mode は {MODES} のいずれか: {mode!r}")
        self.mode, self.port, self.retry = mode, port, retry
        self.frame_timeout, self.ble_name, self.scan_timeout = frame_timeout, ble_name, scan_timeout
        self._lock = threading.Lock()
        self._q: deque = deque(maxlen=600)
        self._logs: deque = deque(maxlen=200)
        self._usb = None                    # 開いているシリアル（指示の送信用）
        self._ble = None                    # (イベントループ, BleakClient)
        self._state, self._transport = "off", None
        self._detail, self._error = "", None
        self._frames = 0
        self._last_rx = 0.0
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    # -- 公開 API ----------------------------------------------------------
    def start(self) -> "CoreS3Link":
        if self._thread is None:
            self._set("wait")
            self._thread = threading.Thread(target=self._guard, name="cores3-link", daemon=True)
            self._thread.start()
        return self

    def drain(self) -> list:
        with self._lock:
            out = list(self._q)
            self._q.clear()
        return out

    def drain_logs(self) -> list:
        with self._lock:
            out = list(self._logs)
            self._logs.clear()
        return out

    def status(self) -> dict:
        with self._lock:
            return {"state": self._state, "transport": self._transport, "detail": self._detail,
                    "error": self._error, "frames": self._frames}

    def send(self, cmd: str) -> bool:
        """CoreS3 へ 1 行の指示を送る。今つながっている経路へ出せたら True（届いたかは見ていない）。"""
        data = (cmd.strip() + "\n").encode("ascii", "ignore")
        with self._lock:
            usb, ble = self._usb, self._ble
        try:
            if usb is not None:
                usb.write(data)
                return True
            if ble is not None:
                loop, client = ble
                asyncio.run_coroutine_threadsafe(client.write_gatt_char(NUS_RX, data, response=False), loop)
                return True
        except Exception:  # noqa: BLE001  切断の直後など。次のフレームで状態が変わる
            pass
        return False

    def close(self) -> None:
        self._stop.set()
        if self._thread is not None:
            # BLE は切断してから終える（つないだまま終えると CoreS3 が広告を再開しない）
            self._thread.join(timeout=self.scan_timeout + 4.0)
            self._thread = None

    # -- 内部 --------------------------------------------------------------
    def _set(self, state: str, error: Optional[str] = None, detail: Optional[str] = None,
             transport: object = False) -> None:
        with self._lock:
            self._state, self._error = state, error
            if detail is not None:
                self._detail = detail
            if transport is not False:
                self._transport = transport

    def _push(self, frame: Frame) -> None:
        with self._lock:
            self._q.append((time.time(), frame))
            self._frames += 1
            self._last_rx = time.monotonic()
            self._state, self._error = "ok", None

    def _take(self, line: str) -> bool:
        """受けた 1 行を取り込む。フレームなら True。"""
        item = parse_line(line) if line else None
        if isinstance(item, Frame):
            self._push(item)
            return True
        if isinstance(item, LogLine) and item.kind in LOG_KINDS:
            with self._lock:
                self._logs.append(item)
        return False

    def _usb_port(self) -> Optional[str]:
        if self.mode == "ble":
            return None
        return self.port or find_usb_port()

    def _guard(self) -> None:
        try:
            self._run()
        except Exception as ex:  # noqa: BLE001  想定外でもアプリは落とさない
            self._set("nodata", f"{type(ex).__name__}: {ex}")

    def _run(self) -> None:
        have_serial, have_bleak = have_module("serial"), have_module("bleak")
        if self.mode == "usb" and not have_serial:
            self._set("nodata", "python3-serial が無い")
            return
        if self.mode == "ble" and not have_bleak:
            self._set("nodata", "python3-bleak が無い")
            return
        if not have_serial and not have_bleak:
            self._set("nodata", "python3-serial も python3-bleak も無い")
            return
        while not self._stop.is_set():
            port = self._usb_port()
            how = choose_transport(self.mode, port, have_serial, have_bleak)
            if how == "usb":
                self._run_usb(port)
            elif how == "ble":
                asyncio.run(self._run_ble(watch_usb=self.mode == "auto" and have_serial))
                continue                       # USB が現れて抜けたときはすぐ USB へ
            else:
                self._set("wait", "CoreS3 が USB に見当たらない（/dev/ttyACM*）", detail="", transport=None)
            self._stop.wait(self.retry)

    def _run_usb(self, port: str) -> None:
        from .reader import CoreS3Reader
        self._set("wait", detail=port, transport="usb")
        try:
            with CoreS3Reader(port=port) as rd:
                with self._lock:
                    self._usb = rd._s
                quiet_since = time.monotonic()
                for raw in rd._raw_lines():           # 読めなかったとき（0.3 秒）は空行が来る
                    if self._stop.is_set():
                        break
                    if self._take(raw):
                        quiet_since = time.monotonic()
                    elif time.monotonic() - quiet_since >= self.frame_timeout:
                        self._set("error", "CoreS3 からデータが来ない")
        except Exception as ex:  # noqa: BLE001  SerialException・OSError（抜かれた）
            self._set("wait", f"{port}: {ex}")
        finally:
            with self._lock:
                self._usb = None

    async def _run_ble(self, watch_usb: bool) -> None:
        """BLE で受ける。止められたとき、または（watch_usb なら）USB が現れたときに戻る。"""
        from bleak import BleakClient, BleakScanner

        def leave() -> bool:
            return self._stop.is_set() or (watch_usb and self._usb_port() is not None)

        asm = LineAssembler()

        def on_notify(_char, data: bytearray) -> None:
            for line in asm.feed(bytes(data)):
                self._take(line)

        while not leave():
            self._set("wait", detail=f"{self.ble_name} を探している", transport="ble")
            try:
                dev = await BleakScanner.find_device_by_name(self.ble_name, timeout=self.scan_timeout)
                if dev is None:
                    self._set("wait", f"{self.ble_name} が BLE で見つからない")
                    continue
                asm.reset()
                async with BleakClient(dev) as client:
                    await client.start_notify(NUS_TX, on_notify)
                    self._set("wait", detail=f"{self.ble_name} {dev.address}")
                    with self._lock:
                        self._ble = (asyncio.get_running_loop(), client)
                    t_conn = time.monotonic()
                    try:
                        while client.is_connected and not leave():
                            await asyncio.sleep(0.2)
                            last = max(self._last_rx, t_conn)
                            if time.monotonic() - last >= self.frame_timeout:
                                self._set("error", "CoreS3 からデータが来ない")
                    finally:
                        with self._lock:
                            self._ble = None
                if not leave():
                    self._set("wait", "BLE が切れた（つなぎ直す）")
            except Exception as ex:  # noqa: BLE001  BleakError・接続中の切断・アダプタ無し
                self._set("wait", f"BLE: {ex}")
                await asyncio.sleep(1.0)


def main() -> None:
    """受信の確認用。`python -m cores3_bridge.link --mode ble --seconds 20`"""
    import argparse
    ap = argparse.ArgumentParser(description="CoreS3 link check (USB / BLE)")
    ap.add_argument("--mode", choices=MODES, default="auto")
    ap.add_argument("--port", default=None)
    ap.add_argument("--seconds", type=float, default=20.0)
    args = ap.parse_args()
    link = CoreS3Link(mode=args.mode, port=args.port).start()
    t0 = time.monotonic()
    n = 0
    try:
        while time.monotonic() - t0 < args.seconds:
            time.sleep(1.0)
            got = link.drain()
            n += len(got)
            st = link.status()
            ina = got[-1][1].ina if got else None
            print("%5.1fs %-5s %-4s 累計 %4d 行  %s  %s" % (
                time.monotonic() - t0, st["state"], st["transport"] or "-", n,
                ("V=%s I=%s" % (ina.v, ina.i)) if ina else "", st["error"] or st["detail"]), flush=True)
    finally:
        link.close()


if __name__ == "__main__":
    main()
