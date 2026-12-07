#!/usr/bin/env bash
# stage.sh — アプリ本体と共通部品を配置する。cwd = apps/lora-mesh-node。
#   $PREFIX/bin/lora-mesh-node                       起動ラッパー
#   $PREFIX/lib/lora-mesh-node/src/*.py              本体（src/../shared を import パスに足す）
#   $PREFIX/lib/lora-mesh-node/shared/fb_ui/         画面・キー入力の共通部品
#   $PREFIX/lib/lora-mesh-node/shared/gnss_at6668/   GNSS ドライバ（Cap の 5V 制御・NMEA）
set -euo pipefail
: "${STAGE:?}"; : "${INSTALL_PREFIX:?}"; : "${PKG_NAME:?}"
LIB="$STAGE$INSTALL_PREFIX/lib/$PKG_NAME"

install -D -m 0755 src/lora_rangetest.py "$LIB/src/lora_rangetest.py"
install -D -m 0644 src/rangetest.py "$LIB/src/rangetest.py"
install -D -m 0644 src/sx1262.py "$LIB/src/sx1262.py"
for pkg in fb_ui gnss_at6668; do
  for f in ../../shared/$pkg/*.py; do
    install -D -m 0644 "$f" "$LIB/shared/$pkg/$(basename "$f")"
  done
done
install -D -m 0755 packaging/launcher.sh "$STAGE$INSTALL_PREFIX/bin/$PKG_NAME"
install -D -m 0644 assets/icon.png "$STAGE$INSTALL_PREFIX/share/images/$PKG_NAME.png"
