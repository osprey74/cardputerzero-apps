"""CoreS3 経由の Chain Encoder 入力（HANDOFF §1.6.1・第一推奨経路）。

CoreS3 を USB でつなぐと `/dev/ttyACM*` が現れる。背景スレッドでこれを探して読み続け、
抜かれたら数秒おきにつなぎ直す。CoreS3 が無いあいだは何も入力が来ないだけで、
アプリ側はキーボード操作のまま動く。

    enc = CoreS3EncoderInput().start()
    inp = enc.drain_input()   # {"red_rot","blue_rot","red_press","blue_press"}
    enc.status()              # {"state": "wait"|"ok"|"noenc"|"error"|"nodata", "detail": ...}
    enc.close()

state: wait=CoreS3 待ち / ok=エンコーダ受信中 / noenc=CoreS3 はあるがエンコーダが居ない /
       error=データが来ない（再試行中）/ nodata=受信部を使えない（pyserial 無し等・停止）

⚠️ 同じポートを別のリーダ（例: 星座盤の CoreS3 方位ソース）が読んでいるときは使わない。
   1 ポート 1 リーダ。そのときは方位ソース側の EncoderAccumulator を使う。
"""
from __future__ import annotations

import glob
import threading
from typing import Optional

from .accumulator import EncoderAccumulator, summarize


def find_acm() -> Optional[str]:
    """`/dev/ttyACM*` の先頭を返す（無ければ None）。"""
    hits = sorted(glob.glob("/dev/ttyACM*"))
    return hits[0] if hits else None


def _reader_class():
    """`shared.cores3_bridge` と `cores3_bridge` のどちらの import パスでも動くようにする。"""
    try:
        from ..cores3_bridge import CoreS3Reader  # type: ignore
    except (ImportError, ValueError):
        from cores3_bridge import CoreS3Reader  # type: ignore
    return CoreS3Reader


class CoreS3EncoderInput:
    """CoreS3 の Chain Encoder（赤 R / 青 B）を読む入力源。"""

    kind = "cores3"

    def __init__(self, port: Optional[str] = None, retry: float = 3.0,
                 frame_timeout: float = 3.0, debounce: float = 0.30):
        self.port, self.retry, self.frame_timeout = port, retry, frame_timeout
        self.acc = EncoderAccumulator(debounce=debounce)
        self._lock = threading.Lock()
        self._state, self._detail = "off", ""
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    # -- 公開 API ----------------------------------------------------------
    def start(self) -> "CoreS3EncoderInput":
        if self._thread is None:
            self._set("wait")
            self._thread = threading.Thread(target=self._guard, name="enc-cores3",
                                            daemon=True)
            self._thread.start()
        return self

    def drain_input(self) -> dict:
        return self.acc.drain()

    def status(self) -> dict:
        with self._lock:
            return {"state": self._state, "detail": self._detail}

    def close(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None

    # -- 内部 --------------------------------------------------------------
    def _set(self, state: str, detail: Optional[str] = None) -> None:
        with self._lock:
            self._state = state
            if detail is not None:
                self._detail = detail

    def _guard(self) -> None:
        try:
            self._run()
        except Exception as ex:  # noqa: BLE001  想定外でもアプリは落とさない
            self._set("nodata", f"{type(ex).__name__}: {ex}")

    def _run(self) -> None:
        try:
            reader_cls = _reader_class()
        except Exception as ex:  # noqa: BLE001  pyserial が無いなど
            self._set("nodata", f"CoreS3 受信部を使えない: {ex}")
            return
        while not self._stop.is_set():
            port = self.port or find_acm()
            if port is None:
                self._set("wait", "CoreS3 が USB に見当たらない")
                self._stop.wait(self.retry)
                continue
            self._set("wait", port)
            self.acc.reset()
            try:
                with reader_cls(port=port) as rd:
                    while not self._stop.is_set():
                        fr = rd.read_frame(timeout=self.frame_timeout)
                        if fr is None:
                            self._set("error", f"{port}: データが来ない")
                            continue
                        self.acc.feed(fr.encoders)
                        if self.acc.seen:
                            self._set("ok", f"{port} {summarize(self.acc.seen)}")
                        else:
                            self._set("noenc", f"{port}: エンコーダが居ない")
            except Exception as ex:  # noqa: BLE001  SerialException・OSError（抜かれた）
                self._set("wait", f"{port}: {ex}")
            self._stop.wait(self.retry)
