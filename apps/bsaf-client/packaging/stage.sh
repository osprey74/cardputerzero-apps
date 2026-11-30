#!/usr/bin/env bash
# stage.sh — アプリ本体・同梱の Bot 定義・shared/fb_ui を配置する。cwd = apps/bsaf-client。
#   $PREFIX/bin/bsaf-client                 起動ラッパー
#   $PREFIX/lib/bsaf-client/src/*.py        本体（src/../shared を import パスに足す）
#   $PREFIX/lib/bsaf-client/bots/*.json     同梱の Bot 定義 JSON（初回起動時に登録）
#   $PREFIX/lib/bsaf-client/shared/fb_ui/   画面・キー入力の共通部品
set -euo pipefail
: "${STAGE:?}"; : "${INSTALL_PREFIX:?}"; : "${PKG_NAME:?}"
LIB="$STAGE$INSTALL_PREFIX/lib/$PKG_NAME"

install -D -m 0755 src/bsaf_client.py "$LIB/src/bsaf_client.py"
install -D -m 0644 src/bsaf.py "$LIB/src/bsaf.py"
install -D -m 0644 src/feed.py "$LIB/src/feed.py"
for f in bots/*.json; do
  install -D -m 0644 "$f" "$LIB/bots/$(basename "$f")"
done
for f in ../../shared/fb_ui/*.py; do
  install -D -m 0644 "$f" "$LIB/shared/fb_ui/$(basename "$f")"
done
install -D -m 0755 packaging/launcher.sh "$STAGE$INSTALL_PREFIX/bin/$PKG_NAME"
install -D -m 0644 assets/icon.png "$STAGE$INSTALL_PREFIX/share/images/$PKG_NAME.png"
