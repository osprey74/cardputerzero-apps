# App13 Tester（`tester`）

CardputerZero で、DC の電圧・電流・電力を測るアプリです。ブレッドボードでの電子工作中に、電源電圧の確認、
消費電流の測定、配線の導通チェックをする用途を想定しています。センサーは M5Stack Unit INA226-10A
（絶縁型・DC 30V・±10A）を使います。画面は 320×170 のフレームバッファへ直接描きます（Python・Pillow＋numpy）。

> ⚠️ **DC 専用です。** 商用の AC 100V は測れません。バス電圧は 30V まで、電流は ±10A までです。
> 市販のテスターの代わりではなく、工作中の手早い確認のための道具です。

仕様の詳細は [HANDOFF_cardputerzero.md §3 App 13](../../HANDOFF_cardputerzero.md) を参照してください。

## つなぎ方

設計書の第一推奨どおり、CoreS3 経由で受けます。CardputerZero の Grove と EXT は使いません。

1. INA226-10A を CoreS3 の Port A に挿す（NCIR ユニットと同居させるときは Hub Unit U006 経由）。CoreS3 には
   `firmware/cores3-frontend`（0.9.3-ble 以降）を書き込んでおく。
2. CoreS3 と CardputerZero を、次のどちらかでつなぐ。
   - **USB**: 本体左の USB Switch を Host 側にし、CoreS3 を本体の USB-A につなぐ。
   - **BLE**: CoreS3 の電源を入れるだけ（電池かモバイルバッテリー）。アプリが `CZ-FRONT` を探してつなぎます。
3. Chain Encoder（赤・青）を CoreS3 の Port C につなぐと、ノブでも操作できます（無くても動きます）。

アプリは `/dev/ttyACM*` があれば USB で受け、無ければ BLE で受けます。BLE で受けている間に USB をつなぐと
USB に切り替わり、USB を抜くと BLE に戻ります。`--usb`／`--ble` で片方に固定できます。両方を同時には読みません。

| 経路 | 特徴 |
|---|---|
| USB | 遅れが小さい。CoreS3 への給電も兼ねる。本体の USB-A をふさぐ |
| BLE | USB-A が空く。値は USB より 0.1〜0.5 秒ほど遅れる。切れたら自動でつなぎ直す |

CoreS3 が TIMER の画面を表示しているあいだは、測定値は送られてきません。

## 画面と結線

画面を切り替えると、その画面に合う結線を 3 秒表示します（結線を変える必要があるときは「結線を変更→」と出ます）。

| 画面 | 内容 | 結線 |
|---|---|---|
| 1 V/A/W | 電圧・電流・電力を大きく表示。それぞれの Max・Min | 結線 1: 電源と負荷の間に直列（IN 側に電源、OUT 側に負荷） |
| 2 電圧 | 電圧だけを表示し、3.3V・5V・12V の目標に対して ±5% 以内なら緑、外れたら赤。ずれ（%）・Max・Min・平均 | 結線 2: OUT＋／OUT− をプローブにする |
| 3 グラフ | 直近 30 秒の電圧と電流の折れ線 | どの結線でも |
| 4 導通 | 電流がしきい値以上なら OK、未満なら NG | 結線 3: 5V → 1kΩ → IN＋、OUT 側をプローブにする |

- 電流は 1A 未満を mA、電力は 1W 未満を mW で表示します。
- 電力は電圧×電流で求めています（INA226 の電力レジスタは 8mW 刻みで、小さい負荷では粗いため）。
- 電圧の画面では、0.2V 未満を「入力なし」として判定しません。
- **導通の画面に入るたびに、1kΩ の抵抗を入れたかを確かめる画面が出ます。** 抵抗なしで 5V をつなぐと大きな電流が
  流れ、ユニットのヒューズが働くことがあります。しきい値の既定は 1.0mA（0.5〜20mA・0.5mA 刻み）です。

## キー操作

カーソルは Fn なしの F／X／C／Z（↑↓→←）でも動きます。

| キー | 動作 |
|---|---|
| Z／C・Tab・1〜4 | 画面の切り替え |
| F／X | 電圧: 目標（3.3・5・12V）を切り替え／導通: しきい値を変える |
| Enter | V/A/W・電圧: 値の保持（HOLD）と解除／導通: 1kΩ の確認 |
| R | Min・Max・平均をリセット |
| L | CSV 記録の開始・停止 |
| Esc | V/A/W の画面へ戻る |
| S | 画面を PNG で保存（`~/tester_shots/`） |
| Q | 終了 |

| ノブ | 回す | 押す |
|---|---|---|
| 赤 | 画面の切り替え | Min・Max・平均をリセット／導通: 1kΩ の確認 |
| 青 | 目標・しきい値の調整 | CSV 記録の開始・停止 |

目標としきい値は `~/.config/cardputerzero/tester.json` に保存します。

## 記録

- 保存先は `~/tester_logs/YYYYMMDD_HHMM.csv`。受けた測定値を 1 行ずつ書きます（CoreS3 は毎秒 5 行送ります）。
- 列: `time`（ISO 8601・本体の時刻）・`timestamp_ms`・`voltage_v`・`current_a`・`power_w`
- 時刻は CardputerZero が値を受けた時刻です。BLE では測定から 0.1〜0.5 秒ほど遅れます。

## まだ無いもの

- 突入電流のキャプチャ、平均化サンプル数の切り替え（CoreS3 のファームウェアの変更が要ります。今は毎秒 5 行）
- ゼロオフセット校正、ブザー・LED での通知、結線のミニアイコン

## 動作確認

```bash
# 疑似データ（5V 無負荷 → 5V 約 235mA → 3.3V 約 12mA → 入力なし → 導通）で画面を確認。PC でも動く
python3 src/tester.py --demo --headless --script "14 shot /tmp/m.png; 14.5 2; 15 shot /tmp/v.png; 16 quit"
python3 -m unittest discover -s tests                                   # 表示・判定・統計・CSV・操作・描画
python3 -m unittest discover -s ../../shared/cores3_bridge/tests -p "test_link.py"   # 経路の選び方・行の組み立て

# 受信だけを確かめる（リポジトリの shared/ で実行。画面は使わない）
cd ../../shared && python3 -m cores3_bridge.link --mode ble --seconds 20
```

## パッケージ

```bash
bash scripts/pack_deb.sh apps/tester                  # 実機上で実行（dpkg-deb が必要）
apt-get -s install ./apps/tester/dist-cz/*.deb        # 試算で他のパッケージが変わらないことを確認
sudo apt install ./apps/tester/dist-cz/*.deb
```

依存は `python3`・`python3-pil`・`python3-numpy`・`python3-serial`・`python3-bleak` です（いずれも Debian の
公式パッケージ）。`shared/fb_ui/`・`shared/cores3_bridge/`・`shared/input_encoder/` を同梱します。導入時に `pi` を
`dialout`・`plugdev`・`bluetooth` グループへ加えます。

## 直結方式の確認スクリプト（旧案）

`tests/ina226_terminal_check.py` は、CoreS3 を使わずに INA226 を PaHUB 経由で CardputerZero の Grove へ
直結する旧案のための確認スクリプトです（`smbus2` が必要）。このアプリでは使いません。
