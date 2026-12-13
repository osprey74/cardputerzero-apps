#!/usr/bin/env bash
# build.sh — Python なのでコンパイル不要。構文チェックのみ（pack_deb.sh から呼ばれる）。
set -euo pipefail
python3 -m py_compile src/tester.py src/meter.py ../../shared/fb_ui/fbui.py \
  ../../shared/cores3_bridge/link.py ../../shared/cores3_bridge/capture.py ../../shared/cores3_bridge/reader.py ../../shared/cores3_bridge/parse.py \
  ../../shared/input_encoder/accumulator.py
echo "[build.sh] py_compile ok" >&2
