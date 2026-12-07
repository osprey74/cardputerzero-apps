"""レンジテストの計算と記録（Nostos フレームの解読・通番・距離・CSV/GPX）。

CSV は Meshtastic Range Test と同じ列（time,sender,rx_snr,num,rx_rssi,distance,hop_limit,payload）に
受信側・送信側の位置などを足した形で、tools/rangetest_analyze.py がそのまま読める。
GPX は受信側（自分）の軌跡。1 点足すごとに閉じタグまで書き直すので、電池切れでも壊れない。
"""
from __future__ import annotations

import math
import os
import struct
import time
from datetime import datetime, timezone

FRAME = struct.Struct("<BBBiiIB")       # version | flags | seq | lat_e7 | lon_e7 | time_unix | crc8
FLAG_FIX, FLAG_HOME = 0x01, 0x02
CSV_COLS = ["time", "sender", "rx_snr", "num", "rx_rssi", "distance", "hop_limit", "payload",
            "seq8", "flags", "rx_lat", "rx_lon", "tx_lat", "tx_lon"]


def crc8(data: bytes) -> int:
    c = 0
    for b in data:
        c ^= b
        for _ in range(8):
            c = ((c << 1) ^ 0x07) & 0xFF if c & 0x80 else (c << 1) & 0xFF
    return c


def decode(data: bytes) -> dict | None:
    """Nostos フレーム（16 バイト・版 1）を解読する。形が違う・CRC 誤りなら None。"""
    if len(data) != FRAME.size or data[0] != 1 or crc8(data[:15]) != data[15]:
        return None
    _v, flags, seq, lat, lon, t, _c = FRAME.unpack(data)
    fix = bool(flags & FLAG_FIX)
    return {"flags": flags, "seq": seq, "lat": lat / 1e7 if fix else None,
            "lon": lon / 1e7 if fix else None, "t": t}


def haversine(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371008.8
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = (math.sin((p2 - p1) / 2) ** 2
         + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2)
    return 2 * r * math.asin(math.sqrt(a))


class SeqCounter:
    """0〜255 で巡回する通番を通し番号に直し、到達率を数える。

    進みが 128 を超える（＝戻った）ときは送信側の再起動や HOME 確定とみなし、欠落とは数えずに
    続きの番号を振る。
    """

    def __init__(self):
        self.first = self.last = self.last8 = None
        self.received = 0
        self.restarts = 0

    def feed(self, seq8: int) -> int | None:
        """通し番号を返す。直前と同じ番号（重複）なら None。"""
        if self.last is None:
            self.first = self.last = seq8
        else:
            d = (seq8 - self.last8) % 256
            if d == 0:
                return None
            if d > 128:
                self.restarts += 1
                d = 1
            self.last += d
        self.last8 = seq8
        self.received += 1
        return self.last

    @property
    def expected(self) -> int:
        return 0 if self.first is None else self.last - self.first + 1

    @property
    def missed(self) -> int:
        return self.expected - self.received


class GpxWriter:
    HEAD = ('<?xml version="1.0" encoding="UTF-8"?>\n'
            '<gpx version="1.1" creator="cardputerzero lora-rangetest" '
            'xmlns="http://www.topografix.com/GPX/1/1">\n<trk><name>{name}</name><trkseg>\n')
    TAIL = "</trkseg></trk>\n</gpx>\n"

    def __init__(self, path: str, name: str):
        self.f = open(path, "w+", encoding="utf-8")
        self.f.write(self.HEAD.format(name=name))
        self.pos = self.f.tell()
        self.f.write(self.TAIL)
        self.f.flush()
        self.points = 0

    def add(self, lat: float, lon: float, alt: float | None, t: float) -> None:
        iso = datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        ele = f"<ele>{alt:.1f}</ele>" if alt is not None else ""
        self.f.seek(self.pos)
        self.f.write(f'<trkpt lat="{lat:.7f}" lon="{lon:.7f}">{ele}<time>{iso}</time></trkpt>\n')
        self.pos = self.f.tell()
        self.f.write(self.TAIL)
        self.f.truncate()
        self.f.flush()
        self.points += 1

    def close(self) -> None:
        self.f.close()


class Session:
    """1 回のレンジテスト。受信と自分の位置を受け取り、CSV と GPX に書き、画面用の値を持つ。"""

    def __init__(self, log_dir: str, stamp: str | None = None):
        os.makedirs(log_dir, exist_ok=True)
        stamp = stamp or time.strftime("%Y%m%d_%H%M%S")
        self.base = os.path.join(log_dir, f"rt_{stamp}")
        self.csv = open(self.base + ".csv", "w", encoding="utf-8", newline="")
        self.csv.write(",".join(CSV_COLS) + "\n")
        self.csv.flush()
        self.gpx = GpxWriter(self.base + ".gpx", f"rt_{stamp}")
        self.seq = SeqCounter()
        self.bad = 0                      # CRC 誤りや形の違うパケット
        self.last = None                  # 直近の受信 {t, rssi, snr, seq, dist}
        self.tx_pos = None                # 送信側の直近の位置
        self.best_dist = None             # 受信できた最遠の距離
        self._last_gpx_t = 0.0

    def on_packet(self, data: bytes, rssi: float, snr: float, crc_ok: bool, me: dict | None,
                  t: float | None = None) -> dict | None:
        t = time.time() if t is None else t
        fr = decode(data) if crc_ok else None
        if fr is None:
            self.bad += 1
            return None
        num = self.seq.feed(fr["seq"])
        if num is None:
            return None
        if fr["lat"] is not None and not fr["flags"] & FLAG_HOME:   # HOME フレームの座標は出発点
            self.tx_pos = (fr["lat"], fr["lon"])
        tx = self.tx_pos
        rx = (me["lat"], me["lon"]) if me else None
        dist = haversine(*rx, *tx) if rx and tx else None
        if dist is not None and (self.best_dist is None or dist > self.best_dist):
            self.best_dist = dist
        self.last = {"t": t, "rssi": rssi, "snr": snr, "seq": num, "dist": dist}

        def f(v, nd=7):
            return "" if v is None else f"{v:.{nd}f}"
        row = [f"{t:.1f}", "c6l", f"{snr:.2f}", str(num), f"{rssi:.1f}", f(dist, 1), "", str(num),
               str(fr["seq"]), f"0x{fr['flags']:02x}", f(rx and rx[0]), f(rx and rx[1]),
               f(tx and tx[0]), f(tx and tx[1])]
        self.csv.write(",".join(row) + "\n")
        self.csv.flush()
        return self.last

    def on_position(self, me: dict, t: float | None = None) -> None:
        """自分の位置を GPX に足す（1 秒に 1 点まで）。"""
        t = time.time() if t is None else t
        if t - self._last_gpx_t >= 1.0:
            self._last_gpx_t = t
            self.gpx.add(me["lat"], me["lon"], me.get("alt"), t)

    def distance_now(self, me: dict | None) -> float | None:
        if me and self.tx_pos:
            return haversine(me["lat"], me["lon"], *self.tx_pos)
        return None

    def close(self) -> None:
        self.csv.close()
        self.gpx.close()
