#!/usr/bin/env bash
# build.sh — Python なのでコンパイル不要。構文チェックのみ（pack_deb.sh から呼ばれる）。
set -euo pipefail
python3 -m py_compile src/sdr_receiver.py src/radio.py src/rtl.py ../../shared/fb_ui/fbui.py ../../shared/input_encoder/*.py ../../shared/cores3_bridge/*.py
echo "[build.sh] py_compile ok" >&2
