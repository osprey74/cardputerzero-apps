#!/usr/bin/env bash
# stage.sh — アプリ本体と shared/fb_ui を配置する。cwd = apps/sdr-receiver。
#   $PREFIX/bin/sdr-receiver                  起動ラッパー
#   $PREFIX/lib/sdr-receiver/src/*.py         本体（src/../shared を import パスに足す）
#   $PREFIX/lib/sdr-receiver/shared/fb_ui/    画面・キー入力の共通部品
#   /etc/modprobe.d/sdr-receiver-dvb.conf     DVB-T ドライバが RTL-SDR を掴まないようにする
set -euo pipefail
: "${STAGE:?}"; : "${INSTALL_PREFIX:?}"; : "${PKG_NAME:?}"
LIB="$STAGE$INSTALL_PREFIX/lib/$PKG_NAME"

install -D -m 0755 src/sdr_receiver.py "$LIB/src/sdr_receiver.py"
install -D -m 0644 src/radio.py "$LIB/src/radio.py"
install -D -m 0644 src/rtl.py "$LIB/src/rtl.py"
for f in ../../shared/fb_ui/*.py; do
  install -D -m 0644 "$f" "$LIB/shared/fb_ui/$(basename "$f")"
done
install -D -m 0755 packaging/launcher.sh "$STAGE$INSTALL_PREFIX/bin/$PKG_NAME"
install -D -m 0644 assets/icon.png "$STAGE$INSTALL_PREFIX/share/images/$PKG_NAME.png"
install -D -m 0644 packaging/blacklist-dvb.conf "$STAGE/etc/modprobe.d/sdr-receiver-dvb.conf"
