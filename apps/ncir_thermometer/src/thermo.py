"""App15 NCIR 温度計の計算部分（画面・センサーに依存しない）。

- Preset / classify   プリセットと判定（上限型＝正常・注意・超過／目標型＝低い・適温・高い）
- Smoother            移動平均（窓は 1・4・8・16 サンプル）
- Stats               Min / Max / 平均（手動リセット）
- Trend               1 秒ごとの平均を最大 30 分ぶん保持（グラフ用）
- Checkpoints         比較用の測定点（最大 8 点）
- CsvLog              CSV 記録（1 秒に 1 行）
"""
from __future__ import annotations

import csv
import os
import time
from collections import deque
from dataclasses import asdict, dataclass
from datetime import datetime
from typing import Optional


def c_to_f(c: float) -> float:
    return c * 9 / 5 + 32


def fmt_temp(c: Optional[float], unit: str = "C", digits: int = 1) -> str:
    if c is None:
        return "—"
    return f"{(c_to_f(c) if unit == 'F' else c):.{digits}f}"


# ---------------------------------------------------------------- プリセット
@dataclass
class Preset:
    name: str
    group: str                 # 業務 / 料理 / 汎用 / カスタム
    kind: str                  # "limit"（上限型）/ "target"（目標型）
    warn: float = 0.0          # limit: 注意の下限 ℃
    alert: float = 0.0         # limit: 超過の下限 ℃
    target: float = 0.0        # target: 目標 ℃
    tol: float = 0.0           # target: 許容幅 ±℃

    def summary(self, unit: str = "C") -> str:
        u = "℉" if unit == "F" else "℃"
        if self.kind == "target":
            tol = self.tol * 9 / 5 if unit == "F" else self.tol
            return f"目標 {fmt_temp(self.target, unit, 0)}±{tol:.0f}{u}"
        return f"注意 {fmt_temp(self.warn, unit, 0)}{u} / 超過 {fmt_temp(self.alert, unit, 0)}{u}"


# 値は仮（HANDOFF §App15 の TODO「プリセット温度の妥当性確認」）。カスタムは設定ファイルに保存する。
DEFAULT_PRESETS = [
    Preset("汎用", "汎用", "limit", warn=80, alert=100),
    Preset("CPU", "業務", "limit", warn=80, alert=90),
    Preset("GPU", "業務", "limit", warn=75, alert=85),
    Preset("サーバ機器", "業務", "limit", warn=60, alert=70),
    Preset("揚げ油", "料理", "target", target=180, tol=10),
    Preset("焼く", "料理", "target", target=200, tol=20),
    Preset("湯", "料理", "target", target=100, tol=5),
    Preset("冷蔵", "料理", "limit", warn=5, alert=10),
    Preset("カスタム", "カスタム", "limit", warn=50, alert=60),
]

# 判定の段階: (キー, 表示名)
LEVELS = {
    "normal": "正常", "warn": "注意", "alert": "超過",
    "low": "低い", "ok": "適温", "high": "高い", "none": "—",
}


def classify(p: Preset, t: Optional[float]) -> str:
    """測定値 t [℃] をプリセットで判定し、LEVELS のキーを返す。"""
    if t is None:
        return "none"
    if p.kind == "target":
        if t < p.target - p.tol:
            return "low"
        if t > p.target + p.tol:
            return "high"
        return "ok"
    if t >= p.alert:
        return "alert"
    if t >= p.warn:
        return "warn"
    return "normal"


def ratio(p: Preset, t: Optional[float]) -> float:
    """バー表示用の位置 0〜1（上限型は超過値で 1、目標型は目標が 0.5）。"""
    if t is None:
        return 0.0
    if p.kind == "target":
        lo, hi = p.target - 3 * p.tol, p.target + 3 * p.tol
    else:
        lo, hi = min(20.0, p.warn - 20), p.alert
    if hi <= lo:
        return 0.0
    return max(0.0, min(1.0, (t - lo) / (hi - lo)))


def presets_from_config(cfg: dict) -> list[Preset]:
    out = [Preset(**asdict(p)) for p in DEFAULT_PRESETS]
    c = cfg.get("custom") or {}
    for p in out:
        if p.group == "カスタム":
            try:
                w, a = float(c.get("warn", p.warn)), float(c.get("alert", p.alert))
                if w < a:
                    p.warn, p.alert = w, a
            except (TypeError, ValueError):
                pass
    return out


# ---------------------------------------------------------------- 平滑化・統計
class Smoother:
    WINDOWS = (1, 4, 8, 16)

    def __init__(self, n: int = 4):
        self.n = n if n in self.WINDOWS else 4
        self.buf: deque = deque(maxlen=max(self.WINDOWS))

    def cycle(self) -> int:
        self.n = self.WINDOWS[(self.WINDOWS.index(self.n) + 1) % len(self.WINDOWS)]
        return self.n

    def add(self, v: float) -> float:
        self.buf.append(v)
        return self.value()

    def value(self) -> Optional[float]:
        if not self.buf:
            return None
        xs = list(self.buf)[-self.n:]
        return sum(xs) / len(xs)


class Stats:
    def __init__(self):
        self.reset()

    def reset(self) -> None:
        self.n = 0
        self.sum = 0.0
        self.min: Optional[float] = None
        self.max: Optional[float] = None
        self.t0 = time.time()

    def add(self, v: Optional[float]) -> None:
        if v is None:
            return
        self.n += 1
        self.sum += v
        self.min = v if self.min is None else min(self.min, v)
        self.max = v if self.max is None else max(self.max, v)

    @property
    def avg(self) -> Optional[float]:
        return self.sum / self.n if self.n else None


# ---------------------------------------------------------------- 推移
class Trend:
    """1 秒ごとの平均（t_obj）を保持する。"""
    RANGES = ((30, "30秒"), (300, "5分"), (1800, "30分"))

    def __init__(self, keep: int = 1800):
        self.points: deque = deque(maxlen=keep)    # (秒の整数, 平均)
        self._sec: Optional[int] = None
        self._acc: list[float] = []

    def add(self, ts: float, v: float) -> Optional[tuple[int, float]]:
        """値を足す。秒が変わって前の秒が確定したら (秒, 平均) を返す。"""
        sec = int(ts)
        done = None
        if self._sec is not None and sec != self._sec and self._acc:
            done = (self._sec, sum(self._acc) / len(self._acc))
            self.points.append(done)
            self._acc = []
        self._sec = sec
        self._acc.append(v)
        return done

    def window(self, span: int, now: float) -> list[tuple[int, float]]:
        lo = now - span
        return [p for p in self.points if p[0] >= lo]


# ---------------------------------------------------------------- 比較用の測定点
@dataclass
class Point:
    no: int
    ts: float
    t_obj: float
    t_amb: Optional[float]


class Checkpoints:
    MAX = 8

    def __init__(self):
        self.items: list[Point] = []
        self._next = 1

    def add(self, ts: float, t_obj: float, t_amb: Optional[float]) -> tuple[Point, bool]:
        """追加する。8 点を超えたら最も古い点を消し、(点, 消したか) を返す。"""
        p = Point(self._next, ts, t_obj, t_amb)
        self._next += 1
        self.items.append(p)
        dropped = len(self.items) > self.MAX
        if dropped:
            self.items.pop(0)
        return p, dropped

    def remove_last(self) -> Optional[Point]:
        return self.items.pop() if self.items else None

    def clear(self) -> None:
        self.items.clear()
        self._next = 1


# ---------------------------------------------------------------- CSV 記録
class CsvLog:
    """~/ncir_logs/YYYYMMDD_HHMM.csv に 1 秒 1 行で書く（行ごとに flush）。"""
    HEADER = ["time", "timestamp_ms", "t_obj_c", "t_amb_c", "preset", "status"]

    def __init__(self, folder: str):
        self.folder = folder
        self.path: Optional[str] = None
        self.rows = 0
        self._f = None
        self._w = None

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
        self.path, self.rows = path, 0
        return path

    def write(self, ts: float, t_obj: float, t_amb: Optional[float], preset: str, status: str) -> None:
        if self._w is None:
            return
        self._w.writerow([datetime.fromtimestamp(ts).isoformat(timespec="seconds"), int(ts * 1000),
                          f"{t_obj:.2f}", "" if t_amb is None else f"{t_amb:.2f}", preset, status])
        self._f.flush()
        self.rows += 1

    def stop(self) -> Optional[str]:
        if self._f is None:
            return None
        self._f.close()
        self._f = self._w = None
        return self.path
