#!/usr/bin/env bash
# stage.sh — アプリ本体と共通部品を配置する。cwd = apps/tester。
#   $PREFIX/bin/tester                          起動ラッパー
#   $PREFIX/lib/tester/src/*.py                 本体（src/../shared を import パスに足す）
#   $PREFIX/lib/tester/shared/fb_ui/            画面・キー入力の共通部品
#   $PREFIX/lib/tester/shared/cores3_bridge/    CoreS3 からの受信（USB／BLE）
#   $PREFIX/lib/tester/shared/input_encoder/    Chain Encoder の回転・押下の集計
set -euo pipefail
: "${STAGE:?}"; : "${INSTALL_PREFIX:?}"; : "${PKG_NAME:?}"
LIB="$STAGE$INSTALL_PREFIX/lib/$PKG_NAME"

install -D -m 0755 src/tester.py "$LIB/src/tester.py"
install -D -m 0644 src/meter.py "$LIB/src/meter.py"
for pkg in fb_ui cores3_bridge input_encoder; do
  for f in ../../shared/$pkg/*.py; do
    install -D -m 0644 "$f" "$LIB/shared/$pkg/$(basename "$f")"
  done
done
install -D -m 0755 packaging/launcher.sh "$STAGE$INSTALL_PREFIX/bin/$PKG_NAME"
install -D -m 0644 assets/icon.png "$STAGE$INSTALL_PREFIX/share/images/$PKG_NAME.png"
