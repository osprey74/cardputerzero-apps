"""radio.py の復調とフィルタの確認（疑似 IQ を使う・実機不要）。"""
import os
import sys
import unittest

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
import radio  # noqa: E402


def audio_spectrum(freq_hz: int, kind: str, blocks: int = 8):
    """局 freq_hz に同調して復調し、音声の振幅スペクトラムと 1 ビンの幅[Hz]を返す。"""
    off = radio.AM_OFFSET_HZ if kind == "am" else 0
    src = radio.DemoSource(radio.SAMPLE_RATE, freq_hz + off, realtime=False)
    mix = np.exp(2j * np.pi * off * np.arange(radio.BLOCK) / radio.SAMPLE_RATE)
    dem = radio.FmDemod() if kind == "fm" else radio.AmDemod()
    out = [dem(radio.iq_from_bytes(src.read(radio.BLOCK * 2)) * mix.astype(np.complex64)) for _ in range(blocks)]
    a = np.concatenate(out[2:])                       # 立ち上がりを捨てる
    assert len(out[0]) == radio.BLOCK // radio.DEC
    spec = np.abs(np.fft.rfft(a * np.hanning(len(a))))
    spec[:5] = 0
    return spec, radio.AUDIO_RATE / len(a)


def demod_tone(freq_hz: int, kind: str) -> float:
    spec, hz = audio_spectrum(freq_hz, kind)
    return np.argmax(spec) * hz


class RadioTest(unittest.TestCase):
    def test_fm_tone(self):
        self.assertAlmostEqual(demod_tone(80_400_000, "fm"), 1000.0, delta=20)

    def test_am_tone(self):
        self.assertAlmostEqual(demod_tone(594_000, "am"), 400.0, delta=20)

    def test_am_rejects_neighbour(self):
        # 567kHz（600Hz の音）は 27kHz 離れている。594kHz に同調したら 600Hz はほぼ聞こえないこと
        spec, hz = audio_spectrum(594_000, "am")
        self.assertLess(spec[round(600 / hz)], spec[round(400 / hz)] * 0.01)
        self.assertAlmostEqual(demod_tone(567_000, "am"), 600.0, delta=20)

    def test_decim_fir_blocks_match_one_shot(self):
        rng = np.random.default_rng(0)
        x = (rng.standard_normal(4000) + 1j * rng.standard_normal(4000)).astype(np.complex64)
        taps = radio.lowpass(31, 50_000, radio.SAMPLE_RATE)
        whole = radio.DecimFIR(taps, 4, np.complex64)(x)
        f = radio.DecimFIR(taps, 4, np.complex64)
        parts = np.concatenate([f(x[:2000]), f(x[2000:])])
        np.testing.assert_allclose(parts, whole, rtol=1e-4, atol=1e-5)


if __name__ == "__main__":
    unittest.main()
