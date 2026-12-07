"""Cap LoRa-1262（SX1262）の受信専用ドライバ。

初期化の手順と配線は tools/sx1262_rx_probe.py（2026-11-17・2026-12-07 に実機で確認）と同じ。
C6L の Nostos ビーコン（923.000MHz / BW125kHz / SF9 / CR4/5 / 同期語 0x3A）を連続受信する。

⚠️ 受信専用: SetTx / SetTxContinuousWave などの送信コマンドは一切発行しない。
   送信を足す場合は Cap LoRa-1262 の工事設計認証（211-251216）の条件
   （922.0〜923.4MHz・125kHz/5mW・1 回 0.4 秒未満・キャリアセンス必須）を満たすこと。

電源: EXT 5V 出力を入れて Cap へ給電し、close() で起動前の状態へ戻す。
同じ Cap の GPS（gnss_at6668.GnssReader）と同時に使うときは、本クラスを先に open() し、
GnssReader を先に close() する（5V を戻す順番を守るため）。
"""
from __future__ import annotations

import subprocess
import time

L5V = "/sys/class/leds/ext_5v_out/brightness"
RST, BUSY, DIO1 = 26, 22, 23
EXP = "0x43"                     # PI4IOE5V6408（P0 = RF スイッチへの給電）


def _sh(c: str) -> str:
    return subprocess.run(c, shell=True, capture_output=True, text=True).stdout.strip()


class Sx1262Rx:
    def __init__(self):
        self.req = None
        self.spi = None
        self.before5v = None

    # ---- 低レベル ----
    def _busy(self) -> bool:
        from gpiod.line import Value
        return self.req.get_value(BUSY) == Value.ACTIVE

    def _dio1(self) -> bool:
        from gpiod.line import Value
        return self.req.get_value(DIO1) == Value.ACTIVE

    def _cmd(self, *b):
        t0 = time.time()
        while self._busy():
            if time.time() - t0 > 1.0:
                raise RuntimeError("SX1262 BUSY stuck high")
            time.sleep(0.0005)
        return self.spi.xfer2(list(b))

    def errors(self) -> int:
        r = self._cmd(0x17, 0, 0, 0)
        return (r[2] << 8) | r[3]

    def rssi(self) -> float:
        """いまのチャンネルの受信強度（dBm）。パケットが無いときは雑音の目安。"""
        return -self._cmd(0x15, 0, 0)[2] / 2.0

    # ---- 開始・終了 ----
    def open(self) -> "Sx1262Rx":
        import gpiod
        import spidev
        from gpiod.line import Direction, Value

        self.before5v = open(L5V).read().strip()
        with open(L5V, "w") as f:
            f.write("1")
        time.sleep(0.6)
        regs = {r: int(_sh(f"/usr/sbin/i2cget -y 1 {EXP} 0x{r:02x}"), 16) for r in (0x03, 0x05, 0x07)}
        for reg, val in ((0x05, regs[0x05] | 0x01), (0x03, regs[0x03] | 0x01), (0x07, regs[0x07] & 0xFE)):
            _sh(f"/usr/sbin/i2cset -y 1 {EXP} 0x{reg:02x} 0x{val:02x}")   # P0 を出力 High
        self.req = gpiod.request_lines("/dev/gpiochip0", consumer="lora-rangetest", config={
            RST: gpiod.LineSettings(direction=Direction.OUTPUT, output_value=Value.ACTIVE),
            BUSY: gpiod.LineSettings(direction=Direction.INPUT),
            DIO1: gpiod.LineSettings(direction=Direction.INPUT)})
        self.spi = spidev.SpiDev()
        self.spi.open(0, 1)
        self.spi.max_speed_hz = 1000000
        self.spi.mode = 0

        self.req.set_value(RST, Value.INACTIVE); time.sleep(0.005)
        self.req.set_value(RST, Value.ACTIVE); time.sleep(0.02)
        c = self._cmd
        c(0x80, 0x00)                           # SetStandby(RC)
        c(0x97, 0x06, 0x00, 0x01, 0x40)         # SetDIO3AsTcxoCtrl(3.0V, 5 ms)
        c(0x07, 0x00, 0x00)                     # ClearDeviceErrors
        c(0x89, 0x7F); time.sleep(0.05)         # Calibrate(all)
        c(0x9D, 0x01)                           # SetDIO2AsRfSwitchCtrl
        c(0x96, 0x01)                           # SetRegulatorMode(DC-DC)
        c(0x8A, 0x01)                           # SetPacketType(LoRa)
        c(0x86, 0x39, 0xB0, 0x00, 0x00)         # SetRfFrequency(923.000 MHz)
        c(0x98, 0xE1, 0xE9); time.sleep(0.05)   # CalibrateImage(902-928)
        c(0x8B, 0x09, 0x04, 0x01, 0x00)         # SF9, BW125, CR4/5, LDRO off
        c(0x8C, 0x00, 0x08, 0x00, 0xFF, 0x01, 0x00)  # preamble 8, explicit hdr, max len, CRC on, std IQ
        c(0x0D, 0x07, 0x40, 0x34, 0xA4)         # LoRa sync word 0x3A (RadioLib encoding)
        c(0x8F, 0x00, 0x00)                     # SetBufferBaseAddress
        c(0x0D, 0x08, 0xAC, 0x96)               # RX boosted gain
        c(0x08, 0x02, 0x66, 0x02, 0x62, 0x00, 0x00, 0x00, 0x00)  # IRQ mask / DIO1 mask
        c(0x02, 0xFF, 0xFF)                     # ClearIrq
        if self.errors() & 0x0020:              # XOSC_START_ERR（TCXO が動いていない）
            raise RuntimeError(f"SX1262 init error 0x{self.errors():04x}")
        c(0x82, 0xFF, 0xFF, 0xFF)               # SetRx(continuous)
        return self

    def poll(self):
        """受信があれば (data, rssi, snr, lora_crc_ok) を返す。無ければ None。"""
        if not self._dio1():
            return None
        r = self._cmd(0x12, 0, 0, 0)
        f = (r[2] << 8) | r[3]
        out = None
        if f & 0x0002:                          # RxDone
            r = self._cmd(0x13, 0, 0, 0)
            n, start = r[2], r[3]
            data = bytes(self._cmd(0x1E, start, 0x00, *([0] * n))[3:])
            ps = self._cmd(0x14, 0, 0, 0, 0)
            snr = (ps[3] - 256 if ps[3] > 127 else ps[3]) / 4.0
            out = (data, -ps[2] / 2.0, snr, not (f & 0x0040))
        self._cmd(0x02, 0xFF, 0xFF)             # ClearIrq（連続受信は続く）
        return out

    def close(self) -> None:
        try:
            if self.spi:
                try:
                    self._cmd(0x80, 0x00)       # Standby
                except Exception:  # noqa: BLE001 — 後始末は続ける
                    pass
                self.spi.close()
            if self.req:
                self.req.release()
        finally:
            self.spi = self.req = None
            if self.before5v is not None:
                with open(L5V, "w") as f:
                    f.write(self.before5v)
                self.before5v = None
