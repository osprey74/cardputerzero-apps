#!/bin/sh
# BSAF Client の起動ラッパー（APPLaunch の Exec）。ESC 長押しでランチャーが終了させる
# （終了時にフィルタ設定を保存する）。
exec /usr/bin/python3 /usr/share/APPLaunch/lib/bsaf-client/src/bsaf_client.py "$@"
