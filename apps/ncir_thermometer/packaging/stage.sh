#!/usr/bin/env bash
# stage.sh — アプリ本体と共通部品を配置する。cwd = apps/ncir_thermometer。
#   $PREFIX/bin/ncir-thermometer                      起動ラッパー
#   $PREFIX/lib/ncir-thermometer/src/*.py             本体（src/../shared を import パスに足す）
#   $PREFIX/lib/ncir-thermometer/shared/fb_ui/        画面・キー入力の共通部品
#   $PREFIX/lib/ncir-thermometer/shared/mlx90614/     NCIR の値の受信（CoreS3 経由）
#   $PREFIX/lib/ncir-thermometer/shared/cores3_bridge/ CoreS3 の USB CDC 受信
set -euo pipefail
: "${STAGE:?}"; : "${INSTALL_PREFIX:?}"; : "${PKG_NAME:?}"
LIB="$STAGE$INSTALL_PREFIX/lib/$PKG_NAME"

install -D -m 0755 src/ncir_thermometer.py "$LIB/src/ncir_thermometer.py"
install -D -m 0644 src/thermo.py "$LIB/src/thermo.py"
for pkg in fb_ui mlx90614 cores3_bridge; do
  for f in ../../shared/$pkg/*.py; do
    install -D -m 0644 "$f" "$LIB/shared/$pkg/$(basename "$f")"
  done
done
install -D -m 0755 packaging/launcher.sh "$STAGE$INSTALL_PREFIX/bin/$PKG_NAME"
install -D -m 0644 assets/icon.png "$STAGE$INSTALL_PREFIX/share/images/$PKG_NAME.png"
