#!/usr/bin/env bash
# build.sh — Python なのでコンパイル不要。構文チェックと Bot 定義 JSON の確認のみ（pack_deb.sh から呼ばれる）。
set -euo pipefail
python3 -m py_compile src/bsaf_client.py src/bsaf.py src/feed.py ../../shared/fb_ui/fbui.py
for f in bots/*.json; do python3 -c "import json,sys; json.load(open(sys.argv[1], encoding='utf-8'))" "$f"; done
echo "[build.sh] py_compile ok" >&2
