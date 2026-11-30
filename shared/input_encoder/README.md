# input_encoder

Chain Encoder（赤 R・青 B の 2 台）を各アプリの操作に使うための共通部品です。
HANDOFF §1.5・§1.6.1・§9.4 の「CoreS3 経由（第一推奨）」の受信側にあたります。

Chain Encoder は CoreS3 の Port C につなぎ、CoreS3（`firmware/cores3-frontend`）を USB で
CardputerZero に挿します。値は `shared/cores3_bridge` で受け取ります。どちらの個体が赤か青かは、
ファームが UID で決めた `role` で見分けます（ケーブルのつなぎ順には左右されません）。

## 構成

| ファイル | 役割 | 依存 |
| --- | --- | --- |
| `accumulator.py` | `EncoderAccumulator`: フレーム列から回転量・押下回数を貯める／`steps_from`: 回転量を段数に直す | 標準ライブラリのみ |
| `cores3.py` | `CoreS3EncoderInput`: `/dev/ttyACM*` を探して背景スレッドで読む。抜き差しに追従 | `shared/cores3_bridge`（pyserial） |
| `tests/` | 単体テスト（CoreS3・pyserial は不要） | — |

## 使い方

```python
from shared.input_encoder import CoreS3EncoderInput

enc = CoreS3EncoderInput().start()      # port=None なら /dev/ttyACM* の先頭を探す
...
inp = enc.drain_input()                 # 前回から届いた分（取り出すとクリア）
# {"red_rot": 3, "blue_rot": 0, "red_press": 1, "blue_press": 0}
enc.status()                            # {"state": "ok", "detail": "/dev/ttyACM0 R+B"}
enc.close()
```

- `*_rot` は回転カウントの合計（符号付き。右回りが正）、`*_press` は押した回数です。
- `state`: `wait`（CoreS3 待ち）／`ok`（受信中）／`noenc`（CoreS3 はあるがエンコーダが無い）／
  `error`（データが来ない・再試行中）／`nodata`（受信部を使えない・停止）。
- CoreS3 が無いあいだは入力が来ないだけです。アプリはキーボード操作のまま動きます。
- 同じポートを別のリーダが読んでいる場合は使えません（1 ポートに読み手は 1 つ）。
  App16 で方位も CoreS3 から取るとき（`--mag-port`）は、方位ソースの中の `EncoderAccumulator` を使います。

## 仕様と注意

- **回転**は累積カウント `cnt` の前回との差を足します。フレームが欠けても合計は合います。
  CoreS3 の再起動などで `cnt` が 0 に戻ったときは、1 フレームで 200 を超える差を無視します。
  接続し直したときや個体が見えなくなったときは、差を取る基準を捨てます。
- **押下**は、ファーム 0.8.0 以降なら押下回数の累積 `pc` の差を足します。ファームがボタンを 15ms ごとに
  読んで数えるので、素早い連打や短い押下も取りこぼしません（2026-11-30 実測で 10/10）。差が負のときや
  1 フレームで 10 を超えるとき（CoreS3 の再起動など）は数えません。
- `pc` の無い旧ファーム（0.7.0 まで）では `btn` の 0→1 を数え、0.3 秒以内に続いた押下は 1 回にまとめます。
  旧ファームは送信時（5Hz）にしかボタンを読まないため、素早い押下を取りこぼします（実測で 10 回中 6 回）。
- 未実装: HANDOFF §9.4 のイベント型 API（`RotateDelta` 等）・LED 制御・EXT UART 直結バックエンド。

## テスト

```bash
python -m unittest discover -s shared/input_encoder/tests
```

## 利用しているアプリ

- App16 `stellar-map`（0.1.9〜）: 星座・惑星のリストと拡大表示の操作
