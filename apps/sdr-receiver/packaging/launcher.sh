#!/bin/sh
# SDR Receiver の起動ラッパー（APPLaunch の Exec）。ESC 長押しでランチャーが終了させる。
exec /usr/bin/python3 /usr/share/APPLaunch/lib/sdr-receiver/src/sdr_receiver.py "$@"
