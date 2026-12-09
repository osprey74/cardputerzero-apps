#!/usr/bin/env python3
"""CoreS3 BLE 試作の受信と測定（CardputerZero 上で動かす・HANDOFF 2026-12-09）。

CoreS3（FW 0.9.0-ble）は USB と BLE（Nordic UART Service の TX 通知）に同じ JSON 行を送り、各行に通し番号
seq を付けている。このスクリプトは BLE で受け、--usb を付けると USB（/dev/ttyACM*）も同時に読み、同じ seq が
届いた時刻の差（BLE で増えた遅れ）を測る。

使い方:
  python3 ble_probe.py --scan                       # CZ-FRONT を探して表示するだけ
  python3 ble_probe.py --seconds 600 --usb auto     # 10 分間 BLE と USB を同時に受けて比べる
  python3 ble_probe.py --seconds 3600 --csv bat.csv # USB なし（バッテリ動作）で受け、残量を記録

必要: python3-bleak（apt）。--usb には python3-serial。
"""
from __future__ import annotations

import argparse
import asyncio
import csv
import glob
import json
import statistics
import threading
import time

from bleak import BleakClient, BleakScanner

NAME = "CZ-FRONT"
NUS_TX = "6e400003-b5a3-f393-e0a9-e50e24dcca9e"


def parse(line: str):
    try:
        return json.loads(line.replace("nan", "null").replace("inf", "null"))
    except ValueError:
        return None


class UsbReader(threading.Thread):
    """USB の行を読み、seq → 受信時刻 を記録する。"""

    def __init__(self, port: str):
        super().__init__(daemon=True)
        import serial
        self.ser = serial.Serial(port, 115200, timeout=0.5)
        self.times: dict[int, float] = {}
        self.stop = False

    def run(self):
        while not self.stop:
            raw = self.ser.readline()
            t = time.monotonic()
            if not raw:
                continue
            obj = parse(raw.decode(errors="ignore"))
            if obj and "seq" in obj:
                self.times[obj["seq"]] = t


async def scan(timeout: float):
    found = await BleakScanner.discover(timeout=timeout, return_adv=True)
    hit = None
    for d, ad in found.values():
        name = ad.local_name or d.name or ""
        if name.startswith(NAME):
            print("FOUND", d.address, name, "rssi", ad.rssi, ad.service_uuids)
            hit = d
    print("devices seen:", len(found))
    return hit


async def receive(args):
    dev = await BleakScanner.find_device_by_name(NAME, timeout=15.0)
    if dev is None:
        print("CZ-FRONT が見つかりません")
        return
    usb = None
    if args.usb:
        port = args.usb if args.usb != "auto" else (sorted(glob.glob("/dev/serial/by-id/*Espressif*")) +
                                                   sorted(glob.glob("/dev/ttyACM*")))[0]
        usb = UsbReader(port)
        usb.start()
        print("USB:", port)

    ble_times: dict[int, float] = {}
    arrivals: list[float] = []
    frames: list[dict] = []
    buf = bytearray()
    disconnects = 0
    writer = None
    if args.csv:
        fh = open(args.csv, "w", newline="")
        writer = csv.writer(fh)
        writer.writerow(["t_s", "seq", "bat_pct", "bat_v", "chg", "fail"])
    t_start = time.monotonic()

    def on_notify(_char, data: bytearray):
        nonlocal buf
        t = time.monotonic()
        buf += data
        while b"\n" in buf:
            line, _, rest = bytes(buf).partition(b"\n")
            buf = bytearray(rest)
            obj = parse(line.decode(errors="ignore"))
            if not obj or "seq" not in obj:
                continue
            ble_times[obj["seq"]] = t
            arrivals.append(t)
            frames.append(obj)
            if writer:
                b = obj.get("bat", {})
                writer.writerow([round(t - t_start, 2), obj["seq"], b.get("pct"), b.get("v"), b.get("chg"),
                                 obj.get("ble", {}).get("fail")])

    def on_disc(_c):
        nonlocal disconnects
        disconnects += 1
        print("切断 %.1fs" % (time.monotonic() - t_start))

    deadline = t_start + args.seconds
    while time.monotonic() < deadline:
        try:
            async with BleakClient(dev, disconnected_callback=on_disc) as client:
                print("接続 MTU", client.mtu_size)
                await client.start_notify(NUS_TX, on_notify)
                last_report = time.monotonic()
                while client.is_connected and time.monotonic() < deadline:
                    await asyncio.sleep(0.5)
                    if time.monotonic() - last_report >= 30:
                        last_report = time.monotonic()
                        print("%4.0fs 受信 %d 行" % (last_report - t_start, len(arrivals)))
        except Exception as e:  # noqa: BLE001
            print("接続エラー:", e)
            await asyncio.sleep(2)
            dev = await BleakScanner.find_device_by_name(NAME, timeout=15.0) or dev

    elapsed = time.monotonic() - t_start
    if usb:
        usb.stop = True
    report(arrivals, frames, ble_times, usb.times if usb else None, disconnects, elapsed)


def report(arrivals, frames, ble_times, usb_times, disconnects, elapsed):
    print("\n==== 結果 ====")
    print("時間 %.0f 秒 / 受信 %d 行（%.2f 行/秒・期待値 5）/ 切断 %d 回" %
          (elapsed, len(arrivals), len(arrivals) / max(elapsed, 1e-6), disconnects))
    if len(arrivals) > 1:
        gaps = [b - a for a, b in zip(arrivals, arrivals[1:])]
        print("行の間隔: 中央 %.0f ms / 最大 %.0f ms / 1 秒超 %d 回" %
              (statistics.median(gaps) * 1000, max(gaps) * 1000, sum(g > 1.0 for g in gaps)))
    if frames:
        seqs = [f["seq"] for f in frames]
        lost = (max(seqs) - min(seqs) + 1) - len(set(seqs))
        print("seq %d〜%d・抜け %d 行・CoreS3 側の送り損ね %s" %
              (min(seqs), max(seqs), lost, frames[-1].get("ble", {}).get("fail")))
        b0, b1 = frames[0].get("bat", {}), frames[-1].get("bat", {})
        print("電池 %s%% (%sV) → %s%% (%sV)" % (b0.get("pct"), b0.get("v"), b1.get("pct"), b1.get("v")))
    if usb_times is not None:
        if usb_times:
            print("USB: %d 行（seq %d〜%d）" % (len(usb_times), min(usb_times), max(usb_times)))
        else:
            print("USB: 0 行")
        common = sorted(set(ble_times) & set(usb_times))
        if common:
            d = [(ble_times[s] - usb_times[s]) * 1000 for s in common]
            d.sort()
            print("BLE − USB の遅れ（%d 行）: 中央 %.0f ms / 90%% %.0f ms / 最大 %.0f ms" %
                  (len(d), d[len(d) // 2], d[int(len(d) * 0.9)], d[-1]))
        else:
            print("USB と BLE で共通の seq がありません")


def main():
    ap = argparse.ArgumentParser(description="CoreS3 BLE probe")
    ap.add_argument("--scan", action="store_true")
    ap.add_argument("--seconds", type=float, default=60)
    ap.add_argument("--usb", help="USB も読んで比べる（ポート名か auto）")
    ap.add_argument("--csv", help="受信した行の時刻・電池を CSV に書く")
    args = ap.parse_args()
    if args.scan:
        asyncio.run(scan(10.0))
    else:
        asyncio.run(receive(args))


if __name__ == "__main__":
    main()
