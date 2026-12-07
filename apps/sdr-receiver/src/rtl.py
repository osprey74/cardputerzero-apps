"""librtlsdr を ctypes で直接呼ぶ最小のラッパー（pyrtlsdr を使わない）。

Debian の librtlsdr0 でも、rtl-sdr-blog 版（RTL-SDR Blog V4 用）でも、同じ関数名・同じ ABI なので
どちらが入っていても動く。使うのは同期読み（read_sync）だけ。

HW の教訓（uConsole の App10 で確認・HANDOFF 2026-07-08）:
- デバイスは 1 回だけ開き、アプリが終わるまで閉じない（V4 は close→reopen でストリームが止まる）
- 同調は読みの合間に行う（ストリーミング中の非同期の同調は i2c -6 で落ちる）
"""
from __future__ import annotations

import ctypes
import ctypes.util


class RtlError(RuntimeError):
    pass


def _load():
    names = [ctypes.util.find_library("rtlsdr"), "librtlsdr.so.0", "librtlsdr.so", "rtlsdr.dll"]
    for n in names:
        if not n:
            continue
        try:
            return ctypes.CDLL(n)
        except OSError:
            continue
    return None


_lib = _load()
if _lib is not None:
    _dev_p = ctypes.c_void_p
    _lib.rtlsdr_get_device_count.restype = ctypes.c_uint32
    _lib.rtlsdr_open.argtypes = [ctypes.POINTER(_dev_p), ctypes.c_uint32]
    for _fn in ("rtlsdr_set_sample_rate", "rtlsdr_set_center_freq"):
        getattr(_lib, _fn).argtypes = [_dev_p, ctypes.c_uint32]
    _lib.rtlsdr_set_tuner_gain_mode.argtypes = [_dev_p, ctypes.c_int]
    _lib.rtlsdr_set_tuner_gain.argtypes = [_dev_p, ctypes.c_int]
    _lib.rtlsdr_reset_buffer.argtypes = [_dev_p]
    _lib.rtlsdr_read_sync.argtypes = [_dev_p, ctypes.c_void_p, ctypes.c_int, ctypes.POINTER(ctypes.c_int)]
    _lib.rtlsdr_close.argtypes = [_dev_p]


def lib_available() -> bool:
    return _lib is not None


def device_count() -> int:
    return int(_lib.rtlsdr_get_device_count()) if _lib is not None else 0


class RtlSdr:
    """1 台目の RTL-SDR を開く。read() は IQ の生バイト（uint8 の I,Q 交互）を返す。"""

    def __init__(self, sample_rate: int, center_hz: int, index: int = 0):
        if _lib is None:
            raise RtlError("librtlsdr not found")
        self._dev = ctypes.c_void_p()
        r = _lib.rtlsdr_open(ctypes.byref(self._dev), index)
        if r < 0:
            self._dev = None
            raise RtlError("rtlsdr_open failed (%d)" % r)   # -6 なら DVB ドライバが掴んでいる
        self._check(_lib.rtlsdr_set_sample_rate(self._dev, sample_rate), "set_sample_rate")
        self._check(_lib.rtlsdr_set_center_freq(self._dev, center_hz), "set_center_freq")
        _lib.rtlsdr_set_tuner_gain_mode(self._dev, 0)        # 0 = 自動ゲイン
        self._buf = None
        self._n = ctypes.c_int(0)

    def _check(self, r: int, what: str) -> None:
        if r < 0:
            self.close()
            raise RtlError("%s failed (%d)" % (what, r))

    def set_center_freq(self, hz: int) -> None:
        _lib.rtlsdr_set_center_freq(self._dev, hz)

    def set_gain(self, tenth_db: int | None) -> None:
        """None で自動ゲイン。数値は 0.1dB 単位（43.9dB なら 439）。読みの合間に呼ぶこと。"""
        if tenth_db is None:
            _lib.rtlsdr_set_tuner_gain_mode(self._dev, 0)
        else:
            _lib.rtlsdr_set_tuner_gain_mode(self._dev, 1)    # 1 = 手動
            _lib.rtlsdr_set_tuner_gain(self._dev, int(tenth_db))

    def reset_buffer(self) -> None:
        _lib.rtlsdr_reset_buffer(self._dev)

    def read(self, nbytes: int) -> bytes:
        if self._buf is None or len(self._buf) != nbytes:
            self._buf = ctypes.create_string_buffer(nbytes)
        r = _lib.rtlsdr_read_sync(self._dev, self._buf, nbytes, ctypes.byref(self._n))
        if r < 0:
            raise RtlError("read_sync failed (%d)" % r)
        return self._buf.raw[: self._n.value]

    def close(self) -> None:
        if self._dev is not None:
            _lib.rtlsdr_close(self._dev)
            self._dev = None
