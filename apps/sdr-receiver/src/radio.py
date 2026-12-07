"""App10 の受信処理（IQ → AM/FM 復調 → 48kHz 音声、スペクトラム、S メータ）。

uConsole 版（bcl_log/bcl_log/sdr.py）を CardputerZero 向けに移したもの。違いは次のとおり。
- scipy を使わず numpy だけで復調する（工場出荷イメージに無いものを増やさない）
- pyrtlsdr の代わりに rtl.py（ctypes）を使う
- 288kHz で読む（uConsole 版は 960kHz）。実機の CPU では 960kHz のフィルタが間に合わない（2026-12-07 実測）。
  帯域を絞るフィルタは RTL2832 の中で済む。代わりに SCOPE の広い表示は ±144kHz になる
- AM は局から AM_OFFSET_HZ ずらして同調し、デジタルで戻す（RTL-SDR の中央に出る直流の山を避ける）。
  FM は 200kHz 幅で 288kHz の中にずらす余地がないので、uConsole 版と同じく中央で受ける
- AM は局の幅（±5kHz）だけ切り出してから包絡線を取る（帯域全体の包絡線だと隣の局が混ざる）
- デバイスはアプリ終了まで閉じない。受信の ON/OFF は読み取りと音声だけを止める
"""
from __future__ import annotations

import gc
import math
import os
import queue
import shutil
import signal
import subprocess
import threading
import time

import numpy as np

SAMPLE_RATE = 288_000            # RTL2832 が受け付ける 225001〜300000 の範囲
AUDIO_RATE = 48_000
DEC = SAMPLE_RATE // AUDIO_RATE   # = 6
BLOCK = 29_184                    # 1 回に読むサンプル数（約 0.1 秒・6 の倍数・バイト数は 512 の倍数）
AM_OFFSET_HZ = 60_000             # AM で局からずらす量（BLOCK 内でちょうど整数周期になる値）
assert BLOCK % DEC == 0 and (BLOCK * 2) % 512 == 0 and AM_OFFSET_HZ * BLOCK % SAMPLE_RATE == 0

# (名前, 既定 kHz, 表示モード, 1 ステップ kHz, 復調)
BANDS = [
    ("FM", 80400, "WFM", 100, "fm"),
    ("MW", 594, "AM", 9, "am"),
    ("SW", 6055, "AM", 5, "am"),
]

SIG_DB_LO, SIG_DB_HI = -24.0, 2.0          # S メータ（IQ 電力 dB → 0..1）。uConsole の実測値
FFT_N = 4096
SPEC_COLS = 320
ZOOM_BINS = round(24_000 / (SAMPLE_RATE / FFT_N))   # ズーム時に見せる中央のビン数（±12kHz）
SPEC_DB_LO, SPEC_DB_HI = -70.0, -15.0


# ---- フィルタ ----
def lowpass(ntaps: int, cutoff: float, fs: float) -> np.ndarray:
    """窓関数法（Hamming）のローパス FIR。直流の利得を 1 にそろえる。"""
    n = np.arange(ntaps) - (ntaps - 1) / 2.0
    h = np.sinc(2.0 * cutoff / fs * n) * np.hamming(ntaps)
    return (h / h.sum()).astype(np.float32)


class DecimFIR:
    """状態を持つ間引き FIR（多相分解）。入力の長さは dec の倍数であること（BLOCK はそうなっている）。

    出力点だけを、位相ごとの np.correlate（C のループ）で計算する。Python で係数ごとに配列演算を
    回す書き方は、実機（CM0）で 1 段目だけで 71ms/ブロックかかり間に合わなかった（2026-12-07）。
    """

    def __init__(self, taps: np.ndarray, dec: int, dtype):
        n = -(-len(taps) // dec) * dec                         # dec の倍数へ 0 で伸ばす（特性は同じ）
        rev = np.concatenate((taps, np.zeros(n - len(taps))))[::-1].astype(np.float32)
        self.phases = [rev[p::dec].copy() for p in range(dec)]
        self.dec = dec
        self.hist = np.zeros(n - 1, dtype=dtype)

    def __call__(self, x: np.ndarray) -> np.ndarray:
        buf = np.concatenate((self.hist, x))
        m = len(x) // self.dec
        out = np.correlate(buf[0::self.dec], self.phases[0], "valid")[:m]
        for p in range(1, self.dec):
            out = out + np.correlate(buf[p::self.dec], self.phases[p], "valid")[:m]
        self.hist = buf[len(buf) - len(self.hist):]
        return out.astype(x.dtype, copy=False)


class FmDemod:
    """WFM: 288k で弁別 →(1/6・15kHz LPF)→ 48k →（75µs デエンファシス）。"""

    def __init__(self):
        self.s1 = DecimFIR(lowpass(105, 15_000, SAMPLE_RATE), DEC, np.float32)
        d = math.exp(-1.0 / (AUDIO_RATE * 75e-6))
        deemph = ((1 - d) * d ** np.arange(31)).astype(np.float32)    # 1 次 IIR を FIR で打ち切り
        self.s2 = DecimFIR(deemph / deemph.sum(), 1, np.float32)
        self.prev = np.complex64(1)
        self.gain = 2.0 * SAMPLE_RATE / (2 * math.pi * 75_000)       # 最大偏移 75kHz を ±2 に

    def __call__(self, x: np.ndarray) -> np.ndarray:
        d = np.angle(x * np.conj(np.concatenate(([self.prev], x[:-1])))).astype(np.float32)
        self.prev = x[-1]
        return np.clip(self.s2(self.s1(d)) * self.gain, -1.0, 1.0)


class AmDemod:
    """AM: 288k →(1/6・20kHz)→ 48k →(5kHz)→ 包絡線。搬送波の平均で正規化する。"""

    def __init__(self):
        self.s1 = DecimFIR(lowpass(47, 20_000, SAMPLE_RATE), DEC, np.complex64)
        self.s2 = DecimFIR(lowpass(63, 5_000, AUDIO_RATE), 1, np.complex64)
        self.avg = 0.0

    def __call__(self, x: np.ndarray) -> np.ndarray:
        env = np.abs(self.s2(self.s1(x)))
        m = float(env.mean()) + 1e-9
        self.avg = m if self.avg == 0.0 else 0.8 * self.avg + 0.2 * m
        return np.clip((env - self.avg) / self.avg * 0.9, -1.0, 1.0)


_U8_LUT = ((np.arange(256) - 127.4) / 127.5).astype(np.float32)


def iq_from_bytes(raw: bytes) -> np.ndarray:
    """uint8 の I,Q 交互 → complex64。表を引いて float32 の I,Q 交互を作り、そのまま complex64 と見なす。"""
    return _U8_LUT[np.frombuffer(raw, dtype=np.uint8)].view(np.complex64)


# ---- PC で画面を確かめるための疑似 IQ 源 ----
class DemoSource:
    """rtl.RtlSdr と同じ形（read / set_center_freq / reset_buffer / close）で疑似 IQ を出す。"""

    STATIONS = [(80_400_000, "fm", 1000.0), (80_000_000, "fm", 700.0), (80_520_000, "fm", 500.0),
                (594_000, "am", 400.0), (567_000, "am", 600.0), (6_055_000, "am", 800.0)]

    def __init__(self, sample_rate: int, center_hz: int, realtime: bool = True):
        self.fs = sample_rate
        self.center = center_hz
        self.realtime = realtime
        self.t = 0.0
        self.rng = np.random.default_rng(1)

    def set_center_freq(self, hz: int) -> None:
        self.center = hz

    def reset_buffer(self) -> None:
        pass

    def read(self, nbytes: int) -> bytes:
        n = nbytes // 2
        t = self.t + np.arange(n) / self.fs
        x = 0.02 * (self.rng.standard_normal(n) + 1j * self.rng.standard_normal(n))
        for f, kind, tone in self.STATIONS:
            off = f - self.center
            if abs(off) >= self.fs / 2:
                continue
            if kind == "fm":
                ph = 2 * math.pi * off * t + (50_000 / tone) * np.sin(2 * math.pi * tone * t)
                x = x + 0.3 * np.exp(1j * ph)
            else:
                x = x + 0.3 * (1 + 0.5 * np.sin(2 * math.pi * tone * t)) * np.exp(2j * math.pi * off * t)
        self.t += n / self.fs
        iq = np.empty(2 * n, dtype=np.uint8)
        iq[0::2] = np.clip(127.4 + 127.5 * x.real, 0, 255)
        iq[1::2] = np.clip(127.4 + 127.5 * x.imag, 0, 255)
        if self.realtime:
            time.sleep(n / self.fs * 0.9)
        return iq.tobytes()

    def close(self) -> None:
        pass


# ---- 受信コントローラ ----
class Receiver:
    def __init__(self, source_factory, audio: bool = True):
        self.source_factory = source_factory      # (sample_rate, center_hz) -> RtlSdr 互換
        self.audio = audio and (shutil.which("pacat") or shutil.which("aplay")) is not None
        self.band_idx = 0
        self.freq_khz = BANDS[0][1]
        self.level = 0.0
        self.level_db = -99.0
        self.error = ""
        self.spectrum = np.full(SPEC_COLS, SPEC_DB_LO, dtype=np.float32)
        self.spec_seq = 0
        self.span_zoom = False
        self._src = None
        self._on = False
        self._quit = False
        self._reset = False
        self._pending_freq = None
        self._threads = []
        self._q = queue.Queue(maxsize=16)
        self._aplay = None
        self._demod = FmDemod()
        self._win = np.hanning(FFT_N).astype(np.float32)
        # AM で局を中央へ戻すミキサー（BLOCK でちょうど整数周期なので毎回同じ表を使える）
        self._mix = np.exp(2j * np.pi * AM_OFFSET_HZ * np.arange(BLOCK) / SAMPLE_RATE).astype(np.complex64)

    # --- 状態 ---
    @property
    def band(self):
        return BANDS[self.band_idx]

    @property
    def running(self) -> bool:
        return self._on

    def freq_label(self) -> str:
        if self.band[0] == "FM":
            return "%.1f MHz" % (self.freq_khz / 1000.0)
        return "%d kHz" % self.freq_khz

    def span_label(self) -> str:
        return "±12 kHz" if self.span_zoom else "±%d kHz" % (SAMPLE_RATE // 2000)

    def _offset_hz(self) -> int:
        return AM_OFFSET_HZ if self.band[4] == "am" else 0

    def _center_hz(self) -> int:
        return int(self.freq_khz * 1000) + self._offset_hz()

    # --- 操作 ---
    def set_band(self, delta: int) -> None:
        self.band_idx = (self.band_idx + delta) % len(BANDS)
        self.freq_khz = self.band[1]
        self._pending_freq = self._center_hz()

    def tune(self, steps: int) -> None:
        self.freq_khz = max(1, self.freq_khz + steps * self.band[3])
        self._pending_freq = self._center_hz()

    def toggle_span(self) -> None:
        self.span_zoom = not self.span_zoom

    def toggle(self) -> None:
        self.stop() if self._on else self.start()

    def start(self) -> None:
        if self._on:
            return
        if self._src is None:                     # 初回だけ開く（以後は閉じない）
            try:
                self._src = self.source_factory(SAMPLE_RATE, self._center_hz())
            except Exception as e:  # noqa: BLE001
                self.error = str(e)
                return
            self._threads = [threading.Thread(target=self._run_reader, daemon=True),
                             threading.Thread(target=self._run_proc, daemon=True)]
            for t in self._threads:
                t.start()
        self.error = ""
        if self.audio:
            env = dict(os.environ)
            env.setdefault("XDG_RUNTIME_DIR", "/run/user/%d" % os.getuid())
            # 実機のスピーカー（ES8389）は PipeWire が掴んでいて、ALSA の default は HDMI を指す
            # （2026-12-07 確認）。そのため PipeWire の pulse 互換口へ pacat で流す。
            if shutil.which("pacat"):
                cmd = ["pacat", "--playback", "--raw", "--format=s16le", "--rate=%d" % AUDIO_RATE,
                       "--channels=1", "--latency-msec=300"]
            else:
                cmd = ["aplay", "-D", os.environ.get("SDR_APLAY_DEVICE", "default"), "-r", str(AUDIO_RATE),
                       "-f", "S16_LE", "-t", "raw", "-c", "1", "--buffer-time=400000", "-"]
            self._aplay = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                start_new_session=True, env=env)
        gc.disable()                              # 受信中は周期 GC で音が途切れないように
        self._reset = True
        self._on = True

    def stop(self) -> None:
        self._on = False
        gc.enable()
        if self._aplay is not None:
            try:
                os.killpg(self._aplay.pid, signal.SIGTERM)
                self._aplay.wait(timeout=1.0)
            except Exception:  # noqa: BLE001
                pass
            self._aplay = None
        self.level = 0.0

    def close(self) -> None:
        self.stop()
        self._quit = True
        for t in self._threads:
            t.join(timeout=2.0)
        if self._src is not None:
            self._src.close()
            self._src = None

    # --- スレッド ---
    def _run_reader(self) -> None:
        """同期読みの密ループ。同調は読みの合間に入れる。止めている間は読まない。"""
        while not self._quit:
            if not self._on:
                time.sleep(0.05)
                continue
            if self._pending_freq is not None:
                hz, self._pending_freq = self._pending_freq, None
                try:
                    self._src.set_center_freq(hz)
                except Exception:  # noqa: BLE001
                    pass
            if self._reset:
                self._reset = False
                self._src.reset_buffer()
            try:
                raw = self._src.read(BLOCK * 2)
            except Exception as e:  # noqa: BLE001
                self.error = str(e)
                self._on = False
                break
            try:
                self._q.put_nowait(raw)
            except queue.Full:
                pass

    def _run_proc(self) -> None:
        kind = None
        while not self._quit:
            try:
                raw = self._q.get(timeout=0.3)
            except queue.Empty:
                continue
            if len(raw) != BLOCK * 2 or not self._on:
                continue
            x = iq_from_bytes(raw)
            f = x.view(np.float32)
            p = float(np.dot(f, f)) / len(x) + 1e-9
            self.level_db = 10.0 * math.log10(p)
            lvl = (self.level_db - SIG_DB_LO) / (SIG_DB_HI - SIG_DB_LO)
            self.level = 0.6 * self.level + 0.4 * max(0.0, min(1.0, lvl))
            if self.band[4] == "am":
                x *= self._mix
            self._update_spectrum(x)
            if self.band[4] != kind:              # バンドが変わったらフィルタの状態も作り直す
                kind = self.band[4]
                self._demod = FmDemod() if kind == "fm" else AmDemod()
            audio = self._demod(x)
            a = self._aplay
            if a is not None and a.stdin is not None:
                try:
                    a.stdin.write((audio * 32767).astype(np.int16).tobytes())
                except (BrokenPipeError, ValueError, OSError):
                    pass

    def _update_spectrum(self, x: np.ndarray) -> None:
        X = np.fft.fftshift(np.fft.fft(x[:FFT_N] * self._win))
        psd = 20.0 * np.log10(np.abs(X) / FFT_N + 1e-9)
        if self.span_zoom:
            c, h = FFT_N // 2, ZOOM_BINS // 2
            psd = psd[c - h:c + h]
        xp = np.linspace(0, len(psd) - 1, SPEC_COLS)
        self.spectrum = np.interp(xp, np.arange(len(psd)), psd).astype(np.float32)
        self.spec_seq += 1
