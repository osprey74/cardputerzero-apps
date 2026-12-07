#!/bin/sh
# LoRa レンジテストの起動ラッパー（APPLaunch の Exec）。ESC 長押しでランチャーが SIGTERM を送ると、
# 記録を閉じ、Cap の 5V 出力と画面の明るさを元に戻してから終了する。
exec /usr/bin/python3 /usr/share/APPLaunch/lib/lora-mesh-node/src/lora_rangetest.py "$@"
