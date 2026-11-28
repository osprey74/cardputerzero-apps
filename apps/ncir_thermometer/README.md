# App15 NCIR Thermometer（`ncir-thermometer`）

CardputerZero で、物体の表面温度を非接触で測るアプリです。センサーは M5Stack NCIR ユニット
（Melexis MLX90614・I2C 0x5A）を使います。機材の発熱点検、PC の CPU／GPU 周りの温度確認、
料理の油温の確認を想定しています。画面は 320×170 のフレームバッファへ直接描きます（Python・Pillow＋numpy）。

> ⚠️ **医療用ではありません。** 体温の測定や発熱のスクリーニングには使えません。

## センサーのつなぎ方

設計書（HANDOFF §App15）の第一推奨どおり、CoreS3 経由で受けます。

1. NCIR ユニットを CoreS3 の Port A に挿す（INA226 と同居させるときは Hub Unit U006 経由）。CoreS3 には
   `firmware/cores3-frontend` を書き込んでおく。
2. 本体左の USB Switch を Host 側にし、CoreS3 を本体の USB-A につなぐ。
3. アプリは `/dev/ttyACM*` を探して、CoreS3 が USB CDC で送る JSON の `ncir`（`t_obj`・`t_amb`）を受けます。
   抜けたら 3 秒おきにつなぎ直します。ポートは `--port` でも指定できます。

本体の Port X（Grove）は使いません。

## 画面

| 画面 | 内容 |
|---|---|
| 1 測定 | 物体温度（大）と判定（色・ラベル）、プリセット名、環境温度・Max・Min・平均・超過回数。下段に閾値のバーとプリセットの値 |
| 2 グラフ | 直近 30 秒／5 分／30 分の推移（1 秒ごとの平均）。注意・超過の線（目標型は適温の範囲）を点線で表示 |
| 3 比較 | Space で記録した測定点（最大 8 点）の時刻・物体温度・1 点目との差・環境温度。最も熱い点を赤で表示 |
| 4 プリセット | プリセットの一覧と値。選んで Enter で適用。カスタムは E で閾値を編集 |

## プリセット

判定は 2 種類です。**上限型**は「正常（緑）→ 注意（黄）→ 超過（赤）」、**目標型**は「低い（青）・適温（緑）・高い（赤）」。

| 区分 | 名前 | 型 | 値 |
|---|---|---|---|
| 汎用 | 汎用 | 上限 | 注意 80℃ / 超過 100℃ |
| 業務 | CPU | 上限 | 注意 80℃ / 超過 90℃ |
| 業務 | GPU | 上限 | 注意 75℃ / 超過 85℃ |
| 業務 | サーバ機器 | 上限 | 注意 60℃ / 超過 70℃ |
| 料理 | 揚げ油 | 目標 | 180±10℃ |
| 料理 | 焼く | 目標 | 200±20℃ |
| 料理 | 湯 | 目標 | 100±5℃ |
| 料理 | 冷蔵 | 上限 | 注意 5℃ / 超過 10℃ |
| カスタム | カスタム | 上限 | 既定 注意 50℃ / 超過 60℃（編集でき、設定に保存） |

値は目安で、妥当性は実機で確かめていきます（HANDOFF §9 の TODO）。

## キー操作

カーソルは Fn なしの F／X／C／Z（↑↓→←）でも動きます。

| キー | 動作 |
|---|---|
| Z／C・Tab・1〜4 | 画面の切り替え |
| F／X | 測定: プリセットを切り替え／グラフ: 表示範囲／比較・プリセット: 選択 |
| Enter | 測定: 値の保持（HOLD）と解除／プリセット: 適用 |
| Space | 今の値を測定点として記録（8 点を超えたら最も古い点を消す） |
| Backspace | 最後の測定点を消す |
| R | Min・Max・平均・超過回数をリセット |
| U | ℃ ⇔ ℉ |
| A | 平滑化（移動平均 1・4・8・16 サンプル。1＝なし） |
| L | CSV 記録の開始・停止 |
| E | プリセット画面でカスタムの閾値を編集（F/X ±1・Z/C ±10・Tab で注意⇔超過・Enter で保存） |
| Esc | 測定画面へ戻る |
| S | 画面を PNG で保存（`~/ncir_shots/`） |
| Q | 終了 |

## 記録

- 保存先は `~/ncir_logs/YYYYMMDD_HHMM.csv`。1 秒ごとの平均を 1 行に書き、行ごとにディスクへ書き込みます。
- 列: `time`（ISO 8601・本体の時刻）・`timestamp_ms`・`t_obj_c`・`t_amb_c`・`preset`・`status`（判定のキー: normal／warn／alert／low／ok／high）

## 動作確認

```bash
# 疑似データ（室温 → 手のひら → 加熱 → 冷却 を 60 秒周期）で画面を確認。PC でも動き、センサーに触れない
python3 src/ncir_thermometer.py --demo --headless --script "4 space; 30 shot /tmp/m.png; 30.5 2; 31 shot /tmp/g.png; 32 quit"
python3 -m unittest discover -s tests                     # 判定・統計・推移・測定点・CSV
python3 -m unittest discover -s ../../shared/mlx90614/tests  # デモの供給元
```

## パッケージ

```bash
bash scripts/pack_deb.sh apps/ncir_thermometer                  # 実機上で実行（dpkg-deb が必要）
apt-get -s install ./apps/ncir_thermometer/dist-cz/*.deb        # 試算で他のパッケージが変わらないことを確認
sudo apt install ./apps/ncir_thermometer/dist-cz/*.deb
```

依存は工場出荷イメージに入っている `python3`・`python3-pil`・`python3-numpy`・`python3-serial` だけです。
`shared/fb_ui/`・`shared/mlx90614/`・`shared/cores3_bridge/` を同梱します。導入時に `pi` を `dialout`・`plugdev`
グループへ加えます（CoreS3 の `/dev/ttyACM0` は `plugdev`。工場出荷の `pi` は両方に入っています）。

## PC 用の PoC（0.1.0）

`thermometer_poc.py` は、PC につないだ CoreS3 から値を受けて Rich TUI に出す最初の試作です
（2026-08-01 に常温とハンダゴテで実測・note 記事 12-1.10 で使用）。設計は [`HANDOFF.md`](HANDOFF.md)。

```bash
pip install rich pyserial
python thermometer_poc.py --port COM5                                            # 実機
python -m apps.ncir_thermometer.thermometer_poc --mock-file shared/cores3_bridge/tests/sample_frames.jsonl  # リポジトリ直下から
python apps/ncir_thermometer/tests/test_thermometer_poc.py                       # テスト
```
