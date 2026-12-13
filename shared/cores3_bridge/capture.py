"""突入電流の記録（CoreS3 FW 0.10.0〜）を、分かれて届く行から 1 つの波形に組み立てる。

CoreS3 は記録が済むと、次の行を順に送る（"cap send" の指示で送り直す）:
    {"log":"cap","ev":"head","id":3,"unit":"10A","lsb":0.00032,"dt_us":498,"gap_us":900,
     "pre":63,"n":480,"thr":0.05,"peak":1.234}
    {"log":"cap","ev":"data","id":3,"off":0,"d":[0,1,0,...]}      # 電流レジスタの生値。×lsb で A
    {"log":"cap","ev":"end","id":3,"n":480}

    asm = CaptureAssembler()
    for log in link.drain_logs():
        cap = asm.feed(log)          # "end" が来たら Capture を返す（欠けがあれば complete=False）
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional


@dataclass
class Capture:
    id: int
    unit: str                   # "10A"／"1A"
    dt_us: float                # しきい値を超えた後の、点の間隔の平均 [µs]
    gap_us: float               # 同じく最大の間隔 [µs]（読み取りが途切れた目安）
    pre: int                    # しきい値を超える前の点数（samples[pre] が超えた点）
    thr: float                  # しきい値 [A]
    samples: list = field(default_factory=list)   # 電流 [A]
    missing: int = 0            # 届かなかった点数

    @property
    def complete(self) -> bool:
        return self.missing == 0 and bool(self.samples)

    @property
    def peak(self) -> Optional[float]:
        """大きさが最大の値（符号付き）。"""
        return max(self.samples, key=abs) if self.samples else None

    def time_ms(self, k: int) -> float:
        """k 番目の点の時刻 [ms]。しきい値を超えた点が 0。"""
        return (k - self.pre) * self.dt_us / 1000.0

    @property
    def above_ms(self) -> float:
        """大きさがしきい値以上だった時間 [ms]（点数×間隔）。"""
        return sum(1 for x in self.samples if abs(x) >= self.thr) * self.dt_us / 1000.0

    @property
    def rate_hz(self) -> Optional[float]:
        return 1e6 / self.dt_us if self.dt_us > 0 else None


class CaptureAssembler:
    def __init__(self):
        self._head: Optional[dict] = None
        self._raw: list = []

    def feed(self, log) -> Optional[Capture]:
        """`{"log":"cap"}` の行（LogLine か dict）を取り込む。結果がそろったら Capture を返す。"""
        d = getattr(log, "data", log)
        if not isinstance(d, dict) or d.get("log") != "cap":
            return None
        ev = d.get("ev")
        try:
            if ev == "head":
                n = int(d["n"])
                if not 0 < n <= 5000:
                    return None
                self._head, self._raw = d, [None] * n
            elif ev == "data" and self._head is not None and d.get("id") == self._head.get("id"):
                off = int(d["off"])
                for k, v in enumerate(d.get("d") or []):
                    if 0 <= off + k < len(self._raw):
                        self._raw[off + k] = int(v)
            elif ev == "end" and self._head is not None and d.get("id") == self._head.get("id"):
                h, raw = self._head, self._raw
                self._head, self._raw = None, []
                lsb = float(h["lsb"])
                return Capture(id=int(h["id"]), unit=str(h.get("unit", "?")), dt_us=float(h.get("dt_us", 0)),
                               gap_us=float(h.get("gap_us", 0)), pre=int(h.get("pre", 0)),
                               thr=float(h.get("thr", 0)),
                               samples=[0.0 if v is None else v * lsb for v in raw],
                               missing=sum(v is None for v in raw))
        except (KeyError, TypeError, ValueError):
            self._head, self._raw = None, []
        return None
