"""Chain Encoder のフレーム列から「回転量」と「押下回数」を貯める純ロジック（標準ライブラリのみ）。

CoreS3 は 5Hz でエンコーダの累積カウント `cnt` とボタンの生値 `btn` を送る。
ここではフレームごとに
  - 回転: 前回の `cnt` との差を役割（R=赤 / B=青）ごとに足す（フレームが欠けても総量は合う）
  - 押下: FW 0.8.0 以降は押下回数の累積 `pc` の差を足す（ファームが 15ms ごとに読んで数える）。
          `pc` の無い旧 FW では `btn` が 0→1 になった回数を数える（チャタリングは debounce 秒以内を 1 回に）。
          旧 FW は送信時（5Hz）にしか読まないため、200ms 未満の押下を取りこぼす
を貯め、`drain()` で前回からの分を取り出してクリアする。

シリアル I/O を持たないので、実機なしで単体テストできる（tests/）。
"""
from __future__ import annotations

import threading
import time
from typing import Callable, Iterable, Optional

ROLES = ("R", "B")


class EncoderAccumulator:
    """役割 R/B ごとの回転累積と押下エッジを貯める（スレッドセーフ）。

    max_jump: 1 フレームの `cnt` 差がこれを超えたら回転として数えない。
              CoreS3 の再起動などで `cnt` が 0 に戻ったときの大ジャンプを無視するため。
    max_press_jump: 1 フレームの `pc` 差がこれを超えたら（または負なら）押下として数えない。
    """

    def __init__(self, debounce: float = 0.30, max_jump: int = 200,
                 max_press_jump: int = 10,
                 clock: Callable[[], float] = time.monotonic):
        self._lock = threading.Lock()
        self._debounce = debounce
        self._max_jump = max_jump
        self._max_press_jump = max_press_jump
        self._prev_pc: dict = {}
        self._clock = clock
        self._rot = {r: 0 for r in ROLES}
        self._press = {r: 0 for r in ROLES}
        self._prev_cnt: dict = {}
        self._prev_btn = {r: 0 for r in ROLES}
        self._last_press_t = {r: float("-inf") for r in ROLES}
        self.frames = 0          # 受けたフレーム数（状態表示用）
        self.seen: set = set()   # 直近フレームに居た役割

    def feed(self, encoders: Iterable) -> None:
        """1 フレーム分のエンコーダ（`role`/`cnt`/`btn` を持つもの）を取り込む。"""
        now = self._clock()
        seen = set()
        with self._lock:
            self.frames += 1
            for e in encoders:
                role = getattr(e, "role", None)
                if role not in ROLES:
                    continue
                seen.add(role)
                prev = self._prev_cnt.get(role)
                if prev is not None:
                    d = e.cnt - prev
                    if abs(d) <= self._max_jump:
                        self._rot[role] += d
                self._prev_cnt[role] = e.cnt
                btn = 1 if e.btn else 0
                pc = getattr(e, "pc", None)
                if pc is not None:                       # FW 0.8.0〜: 押下回数の差
                    prev_pc = self._prev_pc.get(role)
                    if prev_pc is not None and 0 < pc - prev_pc <= self._max_press_jump:
                        self._press[role] += pc - prev_pc
                    self._prev_pc[role] = pc
                elif btn and not self._prev_btn[role]:   # 旧 FW: btn の立ち上がり
                    if now - self._last_press_t[role] > self._debounce:
                        self._press[role] += 1
                        self._last_press_t[role] = now
                self._prev_btn[role] = btn
            # 居なくなった個体は基準を捨てる（挿し直したときに差を取り違えない）
            for role in ROLES:
                if role not in seen:
                    self._prev_cnt.pop(role, None)
                    self._prev_pc.pop(role, None)
                    self._prev_btn[role] = 0
            self.seen = seen

    def reset(self) -> None:
        """接続し直したときに呼ぶ。基準の `cnt` を捨てる（貯まった入力は残す）。"""
        with self._lock:
            self._prev_cnt.clear()
            self._prev_pc.clear()
            self._prev_btn = {r: 0 for r in ROLES}
            self.seen = set()

    def drain(self) -> dict:
        """前回の drain 以降の入力を返してクリアする。

        返り値: {"red_rot", "blue_rot", "red_press", "blue_press"}
        （*_rot=回転カウントの合計（符号付き）、*_press=押下回数）。
        """
        with self._lock:
            out = {"red_rot": self._rot["R"], "blue_rot": self._rot["B"],
                   "red_press": self._press["R"], "blue_press": self._press["B"]}
            for r in ROLES:
                self._rot[r] = 0
                self._press[r] = 0
        return out


NO_INPUT = {"red_rot": 0, "blue_rot": 0, "red_press": 0, "blue_press": 0}


def steps_from(acc: float, delta: float, sens: float) -> tuple[int, float]:
    """回転カウントを感度 sens で「段数」に直す。端数は次回へ持ち越す。

    返り値: (段数, 持ち越し)。例: steps_from(1, 3, 2) -> (2, 0)
    """
    sens = max(1.0, float(sens))
    acc += delta
    steps = int(acc / sens)
    return steps, acc - steps * sens


def summarize(seen: Optional[set]) -> str:
    """直近フレームに居た役割を "R+B" のような短い文字列にする。"""
    return "+".join(r for r in ROLES if seen and r in seen) or "-"
