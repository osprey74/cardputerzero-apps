#!/bin/sh
# NCIR 温度計の起動ラッパー（APPLaunch の Exec）。ESC 長押しでランチャーが SIGTERM を送ると、
# CSV を閉じてから終了する。
exec /usr/bin/python3 /usr/share/APPLaunch/lib/ncir-thermometer/src/ncir_thermometer.py "$@"
