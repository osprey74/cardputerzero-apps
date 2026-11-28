"""MLX90614 の値を背景スレッドで読み続ける供給元（CoreS3 経由／デモ）。

どの供給元も同じ形で使う:
    src.start()
    src.drain()     -> [(time.time(), t_obj, t_amb), ...]  前回から届いた測定値
    src.status()    -> {"state", "error", "detail"}
    src.close()     -> スレッドを止め、触った設定を元に戻す

state: off=停止 / wait=接続待ち / ok=受信中 / error=一時的な失敗（再試行中）/ nodata=見つからない（停止）
"""
from __future__ import annotations

import glob
import math
import random
import threading
import time
from collections import deque
from typing import Optional



class _Base:
    kind = "base"
    title = "—"

    def __init__(self):
        self._lock = threading.Lock()
        self._q: deque = deque(maxlen=600)
        self._state = "off"
        self._error: Optional[str] = None
        self._detail = ""
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def _set(self, state: str, error: Optional[str] = None, detail: Optional[str] = None) -> None:
        with self._lock:
            self._state, self._error = state, error
            if detail is not None:
                self._detail = detail

    def _push(self, t_obj: float, t_amb: Optional[float]) -> None:
        with self._lock:
            self._q.append((time.time(), t_obj, t_amb))
            self._state, self._error = "ok", None

    def drain(self) -> list:
        with self._lock:
            out = list(self._q)
            self._q.clear()
        return out

    def status(self) -> dict:
        with self._lock:
            return {"state": self._state, "error": self._error, "detail": self._detail}

    def start(self) -> "_Base":
        if self._thread is None:
            self._set("wait")
            self._thread = threading.Thread(target=self._guard, name=self.kind, daemon=True)
            self._thread.start()
        return self

    def _guard(self) -> None:
        try:
            self._run()
        except Exception as ex:                      # 想定外でもアプリは落とさない
            self._set("nodata", f"{type(ex).__name__}: {ex}")

    def _run(self) -> None:
        raise NotImplementedError

    def close(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None


def find_acm() -> Optional[str]:
    hits = sorted(glob.glob("/dev/ttyACM*"))
    return hits[0] if hits else None


class CoreS3Source(_Base):
    """CoreS3 フロントエンド（USB CDC・JSON）の `ncir` を受ける。切断されたら数秒おきにつなぎ直す。"""
    kind = "cores3"
    title = "CoreS3"

    def __init__(self, port: Optional[str] = None, retry: float = 3.0, frame_timeout: float = 3.0):
        super().__init__()
        self.port, self.retry, self.frame_timeout = port, retry, frame_timeout

    def _run(self) -> None:
        try:
            from cores3_bridge import CoreS3Reader
        except Exception as ex:                       # pyserial が無いなど
            self._set("nodata", f"CoreS3 受信部を使えない: {ex}")
            return
        while not self._stop.is_set():
            port = self.port or find_acm()
            if port is None:
                self._set("wait", "CoreS3 が USB に見当たらない（/dev/ttyACM*）", detail="")
                self._stop.wait(self.retry)
                continue
            self._set("wait", detail=port)
            try:
                with CoreS3Reader(port=port) as rd:
                    while not self._stop.is_set():
                        fr = rd.read_frame(timeout=self.frame_timeout)
                        if fr is None:
                            self._set("error", "CoreS3 からデータが来ない")
                            continue
                        t = fr.ncir
                        if t is None or t.t_obj is None:
                            self._set("error", "CoreS3 に NCIR の値が無い（ユニット未接続？）")
                            continue
                        self._push(t.t_obj, t.t_amb)
            except Exception as ex:                   # SerialException・OSError（抜かれた）
                self._set("wait", f"{port}: {ex}")
            self._stop.wait(self.retry)


class DemoSource(_Base):
    """PC での画面確認用。室温 → 手のひら → 加熱 → 冷却 を 60 秒周期で繰り返す。"""
    kind = "demo"
    title = "デモ"

    def __init__(self, interval: float = 0.25, speed: float = 1.0):
        super().__init__()
        self.interval, self.speed = interval, speed

    @staticmethod
    def curve(sec: float) -> float:
        s = sec % 60
        if s < 8:
            return 24.0
        if s < 18:
            return 33.5
        if s < 40:                                    # 加熱（120℃ 付近まで）
            return 33.5 + 90 * (1 - math.exp(-(s - 18) / 6))
        return 24 + (123.5 - 24) * math.exp(-(s - 40) / 7)

    def _run(self) -> None:
        rnd = random.Random(7)
        t0 = time.monotonic()
        self._set("ok", detail="疑似データ")
        while not self._stop.wait(self.interval):
            sec = (time.monotonic() - t0) * self.speed
            self._push(self.curve(sec) + rnd.gauss(0, 0.15), 23.6 + rnd.gauss(0, 0.05))
