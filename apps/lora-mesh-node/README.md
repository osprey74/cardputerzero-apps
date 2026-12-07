# App02 lora-mesh-node — LoRa Range Test 0.1.0

固定点に置いた C6L の Nostos ビーコンを、CardputerZero の Cap LoRa-1262（SX1262）で受信し、
同じ Cap の GPS で自分の位置を取って、受信ごとに**距離・RSSI・SNR・到達率**を表示・記録する
レンジテスト用アプリ。**受信のみ**で、電波は送信しない。

## 構成

| 役割 | 機器 | 設定 |
|---|---|---|
| 送信（固定点） | C6L＋Unit GPS | Nostos `firmware/c6l-beacon` の `env:c6l-beacon-fixed`（10 秒ごと・923.0MHz／125kHz／SF9／+6dBm） |
| 受信（持ち歩き） | CardputerZero＋Cap LoRa-1262 | 本アプリ（ランチャー名 LoRa Range Test） |

距離は、フレームに載る C6L の位置と、Cap の GPS で測った自分の位置から計算する。
**両方が測位していないと距離は出ない**（C6L は空の見える場所に置き、測位の音を待つ。
CardputerZero の GPS は起動から測位まで数分かかることがある）。

## 画面とキー

- 左: 送信側までの距離（いまの位置から）、直近の受信の RSSI（受信から 15 秒以内は緑・35 秒以内は黄・それ以降は赤）と SNR
- 右: 最終受信からの秒数と通番、到達率（受信数／送信数・通番の抜けから計算）、最遠受信距離、雑音、CRC 誤り
- 下: GPS の状態、送信側の位置の有無
- キー: **Q 2 回**で保存して終了 / **B** 画面の明るさ（明→暗→消）/ **S** 画面保存

## 記録

起動と同時に `~/lora_rangetest/rt_<日時>.csv`（受信）と `.gpx`（自分の軌跡・1 秒ごと）に書き始める。
どちらも書くたびにディスクへ出すので、電池切れで止まっても記録は残る（GPX は常に閉じた形で書く）。

CSV の列: `time,sender,rx_snr,num,rx_rssi,distance,hop_limit,payload`（Meshtastic Range Test と同じ）＋
`seq8,flags,rx_lat,rx_lon,tx_lat,tx_lon`。通番（0〜255 で巡回）は通し番号に直して `num`／`payload` に入れる。

> ⚠️ 記録には C6L の座標が入る（自宅に置けば自宅の位置）。リポジトリや公開物に載せない。

## 解析

```bash
python tools/rangetest_analyze.py --csv rt_….csv --gpx rt_….gpx --interval 10 --out-dir ./rangetest_out
```

`--fixed` を省略すると、CSV の `tx_lat`／`tx_lon` の中央値を固定局の位置に使う（[tools/README.md](tools/README.md)）。

## 開発

```bash
python -m unittest discover -s apps/lora-mesh-node/tests                       # テスト
python apps/lora-mesh-node/src/lora_rangetest.py --demo --headless \
    --script "30 shot /tmp/a.png; 31 quit"                                      # 画面の確認（架空のデータ）
bash scripts/pack_deb.sh apps/lora-mesh-node                                    # .deb（実機上で）
```

- `src/sx1262.py`: SX1262 の受信専用ドライバ（初期化は `tools/sx1262_rx_probe.py` と同じ）
- `src/rangetest.py`: フレームの解読・通番・距離・CSV／GPX
- `src/lora_rangetest.py`: 画面
- 依存は工場出荷イメージにあるものだけ（Pillow・numpy・spidev・gpiod・i2c-tools）。`sudo` 不要
- 受信アプリを 2 つ同時に起動すると、後の方は GPIO を取れずに失敗する

## 電波法

受信のみ。送信は C6L（工事設計認証 211-250603）が認証条件の範囲（922.0〜923.4MHz・5mW 以下・
1 回 0.4 秒未満・キャリアセンス）で行う。固定点モードの送信時間は 1 時間に約 59 秒
（Nostos `docs/COMPLIANCE.md` の総量 360 秒以下）。
