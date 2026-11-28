#!/usr/bin/env bash
# build.sh — Python なのでコンパイル不要。構文チェックのみ（pack_deb.sh から呼ばれる）。
set -euo pipefail
python3 -m py_compile src/ncir_thermometer.py src/thermo.py ../../shared/fb_ui/fbui.py \
  ../../shared/mlx90614/source.py \
  ../../shared/cores3_bridge/reader.py ../../shared/cores3_bridge/parse.py
echo "[build.sh] py_compile ok" >&2
