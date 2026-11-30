# App05 BSAF Client（bsaf-client）

BSAF v1（[bsaf-protocol](https://github.com/osprey74/bsaf-protocol)）のタグ付き防災情報を、
Bluesky の公開 API から受け取って表示する CardputerZero 用アプリです。
Bot 定義 JSON から BSAF タグ（種別・程度・地域）のフィルタ画面を組み立て、
選んだ条件に合う情報だけを表示します。受信のみで、Bluesky へのログイン・投稿はしません。

![画面例](docs/screenshot.png)

## 受信する Bot（同梱）

| Bot | 内容 | 定義 |
| --- | --- | --- |
| `@jma-alert-bot.bsky.social` | 地震・津波・噴火・降灰・南海トラフ臨時情報（気象庁 防災情報 XML） | [bots/jma-alert-bot.json](bots/jma-alert-bot.json) |
| `@bsaf-kikikuru-bot.bsky.social` | 気象警報・注意報・土砂災害・線状降水帯・台風など（都道府県単位） | [bots/bsaf-kikikuru-bot.json](bots/bsaf-kikikuru-bot.json) |

初回起動時に同梱の定義を登録します。フィルタの既定は**全国・全種別**です。
定義の `self_url` を 12 時間ごとに取りに行き、`updated_at` が新しければ更新します。
増えた選択肢は有効で追加し、画面の下端に知らせます（仕様「更新メカニズム」）。

## 仕組み

- `public.api.bsky.app` の `app.bsky.feed.getAuthorFeed` で、登録した Bot の投稿を 30 秒ごとに取得します
  （認証なし・Python 標準ライブラリの `urllib` のみ）。前回から投稿が多く出ていれば、受信済みの投稿に
  行き当たるまで最大 3 ページさかのぼります。返信・リポスト・他人の投稿は除きます。
- 起動直後の 1 回目は履歴として取り込みます。それ以降に届いたものに `NEW` を付け、下端に知らせます。
- **重複の折り畳み**: **別の Bot** から届いた `type`+`value`+`time`+`target` が一致する投稿は、最初の 1 件に
  まとめて「+N」と表示します（仕様 §4）。同じ Bot の同じタグの投稿は別の情報（例: 別の火山の降灰予報）
  なので、まとめません。
- 並び順は発生時刻（`time` タグ）の新しい順です。
- 本文の絵文字は、実機のフォント（Noto Sans CJK）に無いので取り除きます。代わりに重大度の色の印を付けます。
- 送る情報は、公開されている Bot の DID と Bot 定義の URL だけです。

## 画面と操作

| 画面 | 操作 |
| --- | --- |
| 一覧 | `F`/`X` 選択・`Enter` 詳細・`Tab` フィルタ設定・`R` 今すぐ取得 |
| 詳細 | `F`/`X` スクロール・`Esc` 一覧へ。別の Bot も報告していれば下端に「他 N 件の Bot も報告」 |
| フィルタ設定 | Bot → タグ（種別・程度・地域）→ 選択肢。`Enter`/`Space` 切替・`A` 全部有効・`N` 全部無効・`Esc` 戻る（戻るときに保存） |

共通: `S` 画面保存（`~/bsaf_shots/`）・`Q` 終了。標準ランチャーの ESC 長押しでも終了します（設定は保存）。

色: 灰＝解除・震度 1〜2・情報 / 黄＝注意報・震度 3 / 橙＝震度 4 / 赤＝警報・震度 5 弱〜5 強 / 紫＝特別警報・震度 6 弱以上。

## ファイル

| パス | 内容 |
| --- | --- |
| `~/.config/cardputerzero/bsaf_client.json` | 登録 Bot の定義とフィルタ設定（消すと同梱の定義・全部有効に戻る） |
| `~/bsaf_logs/bsaf_YYYYMMDD.jsonl` | 起動後に受信した投稿のログ（タグ・本文・表示対象か・重複か） |

## 使い方（PC・実機なしで確認）

```bash
python -m unittest discover -s apps/bsaf-client/tests                      # 単体テスト（通信なし）
python apps/bsaf-client/src/bsaf_client.py --demo --headless \
    --script "3 shot /tmp/a.png; 4 enter; 5 shot /tmp/b.png; 6 quit"          # 疑似データ（6 秒後に新着）
python apps/bsaf-client/src/bsaf_client.py --headless --config /tmp/cfg.json \
    --log-dir "" --script "8 shot /tmp/live.png; 9 quit"                        # 実データ（公開 API）
```

## 実機への導入

```bash
# 実機: パッケージ生成（scripts/pack_deb.sh・shared/fb_ui・apps/bsaf-client を送っておく）
bash scripts/pack_deb.sh apps/bsaf-client
apt-get -s install ./apps/bsaf-client/dist-cz/bsaf-client_*.deb   # 試算（カメラ関連が巻き込まれないこと）
sudo apt install   ./apps/bsaf-client/dist-cz/bsaf-client_*.deb
```

Wi-Fi に接続した状態で、標準ランチャーから「BSAF Client」を起動します。

## 状態

| 部位 | 状態 |
| --- | --- |
| タグ解析・Bot 定義・フィルタ・重複の折り畳み | ✅ 実装（0.1.0・単体テスト） |
| Bluesky 公開 API からの受信 | ✅ PC で実データの取得と表示を確認（2026-11-30） |
| 実機での動作 | ✅ 実機で確認（2026-11-30）: ランチャーからの起動・一覧と詳細・フィルタ設定で外した項目が一覧から消えること・再起動後も設定が残ること |
| アラート音 | ⬜ 未実装 |
| MQTT・LoRa（副系統） | ⬜ 保留（HANDOFF §3 App05） |
| Bot の追加登録・登録解除の画面 | ⬜ 未実装（同梱の 2 Bot のみ） |
