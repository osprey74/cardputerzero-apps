#!/bin/sh
# テスターの起動ラッパー（APPLaunch の Exec）。ESC 長押しでランチャーが SIGTERM を送ると、
# CSV を閉じ、BLE を切断してから終了する。
exec /usr/bin/python3 /usr/share/APPLaunch/lib/tester/src/tester.py "$@"
