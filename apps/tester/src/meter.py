"""App13 テスターの計算部分（画面・受信経路に依存しない）。

- fmt_volt / fmt_amp / fmt_watt   表示用の文字列（電流は mA／A、電力は mW／W を自動で切り替える）
- judge_voltage                   電圧プリセット（3.3・5・12V）に対する ±5% の判定
- continuity                      導通の判定（電流がしきい値以上なら OK）
- Stats                           Min / Max / 平均（手動リセット）
- History                         直近の (時刻, V, A) を保持（グラフ用）
- CsvLog                          CSV 記録（受けた測定値を 1 行ずつ）
- DemoSource                      PC での画面確認用の疑似データ
"""
from __future__ import annotations

import csv
import os
import random
import threading
import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime
from typing import Optional

V_PRESETS = (3.3, 5.0, 12.0)
V_TOL = 0.05                 # ±5%
V_OPEN = 0.2                 # これ未満は「入力なし」として判定しない
CONT_MIN_MA, CONT_MAX_MA, CONT_STEP_MA = 0.5, 20.0, 0.5
CONT_DEFAULT_MA = 1.0        # 5V＋1kΩ で約 5mA 流れる（INA226-10A の電流の刻みは 0.32mA）


@dataclass
class Sample:
    ts: float
    v: float                 # バス電圧 [V]（OUT 側）
    i: float                 # 電流 [A]（IN→OUT が正）
    p: float                 # 電力 [W]（V×I）


# ---------------------------------------------------------------- 表示
def fmt_volt(v: Optional[float]) -> tuple[str, str]:
    return ("—", "V") if v is None else (f"{v:.3f}", "V")


def _auto(x: Optional[float], unit: str) -> tuple[str, str]:
    if x is None:
        return "—", unit
    if abs(x) < 0.9995:
        return f"{x * 1000:.1f}", "m" + unit
    return f"{x:.3f}", unit


def fmt_amp(i: Optional[float]) -> tuple[str, str]:
    return _auto(i, "A")


def fmt_watt(p: Optional[float]) -> tuple[str, str]:
    return _auto(p, "W")


def joined(pair: tuple[str, str]) -> str:
    return pair[0] if pair[0] == "—" else pair[0] + pair[1]


# ---------------------------------------------------------------- 判定
def judge_voltage(v: Optional[float], target: float, tol: float = V_TOL) -> tuple[str, Optional[float]]:
    """(判定, 目標からのずれ %) を返す。判定は none / open / ok / low / high。"""
    if v is None:
        return "none", None
    if abs(v) < V_OPEN:
        return "open", None
    dev = (v - target) / target * 100
    if abs(v - target) <= target * tol + 1e-9:
        return "ok", dev
    return ("low" if v < target else "high"), dev


def continuity(i: Optional[float], threshold_ma: float) -> str:
    """電流の大きさがしきい値以上なら ok、未満なら ng。値が無ければ none。"""
    if i is None:
        return "none"
    return "ok" if abs(i) * 1000 >= threshold_ma else "ng"


def clamp_threshold(ma: float) -> float:
    return max(CONT_MIN_MA, min(CONT_MAX_MA, round(ma / CONT_STEP_MA) * CONT_STEP_MA))


# ---------------------------------------------------------------- 統計・履歴
class Stats:
    def __init__(self):
        self.reset()

    def reset(self) -> None:
        self.n = 0
        self.sum = 0.0
        self.min: Optional[float] = None
        self.max: Optional[float] = None

    def add(self, x: float) -> None:
        self.n += 1
        self.sum += x
        self.min = x if self.min is None else min(self.min, x)
        self.max = x if self.max is None else max(self.max, x)

    @property
    def avg(self) -> Optional[float]:
        return self.sum / self.n if self.n else None


class History:
    """直近の測定値（CoreS3 は毎秒 5 行送る）。"""

    def __init__(self, keep: int = 400):
        self.points: deque = deque(maxlen=keep)

    def add(self, s: Sample) -> None:
        self.points.append((s.ts, s.v, s.i))

    def window(self, span: float, now: float) -> list:
        lo = now - span
        return [p for p in self.points if p[0] >= lo]


def axis_range(vals: list, min_span: float) -> tuple[float, float]:
    """グラフの縦軸。値の幅が狭いときは min_span まで広げる。"""
    if not vals:
        return 0.0, min_span
    lo, hi = min(vals), max(vals)
    if hi - lo < min_span:
        mid = (lo + hi) / 2
        lo, hi = mid - min_span / 2, mid + min_span / 2
    pad = (hi - lo) * 0.1
    return lo - pad, hi + pad


# ---------------------------------------------------------------- CSV 記録
class CsvLog:
    """<folder>/YYYYMMDD_HHMM.csv に、受けた測定値を 1 行ずつ書く（1 秒ごとに flush）。"""
    HEADER = ["time", "timestamp_ms", "voltage_v", "current_a", "power_w"]

    def __init__(self, folder: str):
        self.folder = folder
        self.path: Optional[str] = None
        self.rows = 0
        self._f = None
        self._w = None
        self._flushed = 0

    @property
    def active(self) -> bool:
        return self._f is not None

    def start(self, now: Optional[float] = None) -> str:
        now = time.time() if now is None else now
        os.makedirs(self.folder, exist_ok=True)
        base = datetime.fromtimestamp(now).strftime("%Y%m%d_%H%M")
        path = os.path.join(self.folder, base + ".csv")
        k = 2
        while os.path.exists(path):                  # 同じ分に 2 回始めたとき
            path = os.path.join(self.folder, f"{base}_{k}.csv")
            k += 1
        self._f = open(path, "w", newline="", encoding="utf-8")
        self._w = csv.writer(self._f)
        self._w.writerow(self.HEADER)
        self._f.flush()
        self.path, self.rows, self._flushed = path, 0, int(now)
        return path

    def write(self, s: Sample) -> None:
        if self._w is None:
            return
        self._w.writerow([datetime.fromtimestamp(s.ts).isoformat(timespec="milliseconds"), int(s.ts * 1000),
                          f"{s.v:.3f}", f"{s.i:.4f}", f"{s.p:.4f}"])
        self.rows += 1
        if int(s.ts) != self._flushed:
            self._f.flush()
            self._flushed = int(s.ts)

    def stop(self) -> Optional[str]:
        if self._f is None:
            return None
        self._f.close()
        self._f = self._w = None
        return self.path


# ---------------------------------------------------------------- デモ
class DemoSource:
    """PC での画面確認用。CoreS3Link と同じ形（start／drain／status／close）で疑似の Frame を返す。

    60 秒周期: 5V の無負荷 → 5V で約 235mA → 3.3V で約 12mA → 入力なし → 導通（約 5mA）
    """

    def __init__(self, interval: float = 0.2):
        self.interval = interval
        self._lock = threading.Lock()
        self._q: deque = deque(maxlen=600)
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._frames = 0

    @staticmethod
    def curve(sec: float) -> tuple[float, float]:
        s = sec % 60
        if s < 10:
            return 5.018, 0.0
        if s < 30:
            return 4.96, 0.2346
        if s < 40:
            return 3.31, 0.0122
        if s < 50:
            return 0.0, 0.0
        return 0.012, 0.0051

    def start(self) -> "DemoSource":
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, name="demo", daemon=True)
            self._thread.start()
        return self

    def _run(self) -> None:
        from cores3_bridge import Battery, Frame, Power
        rnd = random.Random(7)
        t0 = time.monotonic()
        while not self._stop.wait(self.interval):
            v, i = self.curve(time.monotonic() - t0)
            v = max(0.0, v + rnd.gauss(0, 0.002))
            i = i + (rnd.gauss(0, 0.0003) if i else 0.0)
            fr = Frame(bat=Battery(pct=87, chg=0, v=3.95), ina=Power(v=v, i=i, p=v * i))
            with self._lock:
                self._q.append((time.time(), fr))
                self._frames += 1

    def drain(self) -> list:
        with self._lock:
            out = list(self._q)
            self._q.clear()
        return out

    def status(self) -> dict:
        return {"state": "ok", "transport": "demo", "detail": "疑似データ", "error": None,
                "frames": self._frames}

    def close(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None
