# CardputerZero Apps

> M5Stack CardputerZero (Raspberry Pi CM0 搭載) 向けアプリケーション群

## プロジェクト概要

M5Stack CardputerZero 向けに開発するアプリ群のモノレポ。方針は Rust 第一（HANDOFF §2.7.6）だが、2026-11-19 時点の実装済みアプリはすべて Python（`/dev/fb0` 直描画のフレームバッファ UI・共通部品 `shared/fb_ui`）で作っている。詳細仕様は [HANDOFF_cardputerzero.md](HANDOFF_cardputerzero.md) を参照。

## ターゲットデバイス

- **SoC**: Broadcom BCM2837 (Raspberry Pi CM0 / RP3A0) / Quad-core Cortex-A53 @ 1GHz (aarch64)
- **RAM**: 512MB LPDDR2
- **LCD**: 1.9" ST7789v3 / native 170×320（縦）※本プロジェクトは 320×170 横向き運用
- **センサー**: BMI270（6軸 IMU・I2C `0x68`）＋ BMM150（3軸地磁気・`0x10`）／RX8130CE RTC（`0x32`）／キーボード TCA8418（`0x34`）
  - ⚠️ **BMM150 は Kickstarter 版のみ搭載**（EOL・retail 版は非搭載／Lite は元々 IMU 無し・KS Update #11 2026-08-13）。「磁力計内蔵＝単体で方位取得可」は **KS 版限定**。App16 星座盤は方位を CoreS3 の BMM150 経由で取得する設計のため実装影響なし（retail 配布時のみ CoreS3 or 手動アライン必須）
- **AppStore サイト状態**: `cardputer.cc` は **beta**（Hub は work in progress・KS Update #11）
- **バッテリ**: 3.7V 1750mAh（NTC 内蔵・BQ27220YZFR 燃料計・充電 5V/2A）
- **OS**: Raspberry Pi OS (Debian Linux ベース)
- **Launcher**: LVGL ベース GUI Launcher
- **AppStore**: 公式サイト https://cardputer.cc/ （Hub / AppStore & Registry・Web エミュレータ `/emulator/`）／開発者ポータル https://dev.cardputer.cc/ ／apt リポジトリ https://github.com/m5stack/CardputerZeroRepository
  - 配布は `.deb`・メタは `app-builder.json`（`app.yaml` は非公式・旧）。レジストリはパッケージ名**先着順**（名前照合は `-` `_` `.` を無視）。ショップ掲載はスクショ 320×170 PNG 最大6・正方形 PNG アイコン。SDK/Kernel docs は公式に "coming soon"（2026-08-13 時点）

## アプリ一覧

一次資料は HANDOFF §3（各アプリの仕様と機能一覧）。App12 は App10 に統合したため欠番（2026-06-07）。

| ID | アプリ | 優先度 | 主機能 | 現状（2026-11-19） |
|---|---|---|---|---|
| 01 | `gps-logger` | ★★★★★ | AT6668 GNSS による GPX ロガー（天球図・軌跡・統計） | 0.1.0 実装済み・Python・実機で測位確認 |
| 02 | `lora-mesh-node` | ★★★★☆ | SX1262 + Meshtastic 互換ノード | 0.1.0 レンジテスト受信を実装・Python・実機で動作確認（室内 2026-12-07）。持ち出しての受信は約 130m で途切れた（推定・出発前に未測位のため距離ごとの計測はやり直し）。Cap LoRa-1262 の交換品で GPS と LoRa の受信を確認 |
| 03 | `nfc-toolkit` | ★★★★☆ | ST25R3916 による NFC 学習ツール（Cap CC1101） | 未着手 |
| 04 | `subghz-sniffer` | ★★★☆☆ | CC1101 Sub-GHz 受信解析（Cap CC1101） | 未着手 |
| 05 | `bsaf-client` | ★★★★☆ | BSAF v1 防災アラート受信（Bluesky 公開 API・BSAF タグのフィルタ） | 0.1.0 実装済み・Python・実機で動作確認（起動・フィルタ・設定の保存 2026-11-30） |
| 06 | `edge-ai` | ★★★☆☆ | 軽量 LLM オフラインアシスタント | 未着手 |
| 07 | `wifi-analyzer` | ★★★☆☆ | Wi-Fi 環境解析（AP 一覧・チャンネルマップ・信号グラフ） | 0.1.1 実装済み・Python |
| 08 | `nfc-checkpoint` | ★★★☆☆ | NFC タグ × GPS 座標のチェックポイント記録（Cap 2 種を差し替え） | 未着手 |
| 09 | `nfc-lora-auth` | ★★☆☆☆ | NFC × LoRa オフグリッド認証 PoC（研究・学習用途） | 未着手 |
| 10 | `sdr-receiver` | ★★★★☆ | RTL-SDR V4 による広帯域受信（旧 App12 統合・BCL ログモード） | 0.4.1 受信と SCOPE を移植・Python・実機で FM 受信と試聴を確認（2026-12-07・288kHz で読む・音声は pacat で PipeWire へ）。CoreS3 経由の Chain Encoder 操作を追加（実機で確認）。15m ワイヤーで短波を試聴（6170kHz・2026-12-07）。自動ゲインで入口が飽和するため G キーでゲインを切り替え、AM の既定は 43.9dB（0.3.1）。既知局リストから選局・局名表示（0.4.0）。BCL ログは uConsole 版（`bcl_log/`）のみ |
| 11 | `lan-scanner` | ★★★★☆ | 接続中サブネットの機器発見・ポート確認 | 0.1.1 実装済み・Python |
| 13 | `tester` | ★★★★☆ | INA226 DC 電圧/電流テスター（CoreS3 の Port A に挿し USB か BLE で受信） | 0.2.1 実装済み・Python・実機に導入し BLE と USB の両方で測定を確認（2026-12-13）。ノブ操作・導通チェック・CSV 記録・抜き差しでの経路の自動切り替えも確認。0.2.0 で突入電流の記録・平均回数の切り替え・ゼロ点の補正・導通の音・LED・結線の図を追加（CoreS3 の FW 0.10.0 以降が要る・総司様が導入して確認）。0.2.1 で結線の図に端子台 A〜D の名前を追加。突入電流は DC ファンで USB と BLE の両方の記録を確認（2026-12-16・1A 版と 10A 版・間隔 約 0.36ms・欠け 0） |
| 14 | `qr-toolkit` | ★★★★☆ | IMX219 カメラによる QR 読取・解析・構造学習（標準版限定） | 未着手（フォルダ未作成） |
| 15 | `ncir_thermometer` | ★★★☆☆ | MLX90614 非接触温度センサ（CoreS3 の Port A に挿し USB で受信 / 業務点検・PC サーマル・料理補助） | 0.2.0 実装済み・Python・実機で CoreS3 経由の表示を確認（2026-11-28） |
| 16 | `stellar-map` | ★★★☆☆ | オフライン星座盤（Skyfield＋HYG／内蔵 RTC・GNSS・NTP／HDMI プラネタリウム） | 0.1.10 実装済み・Python・実機で動作確認（HDMI 自動切替・LCD の明るさとラベル調整 2026-11-28）。CoreS3 経由の Chain Encoder 操作を追加（2026-11-30・実機で確認・素早い押下は CoreS3 FW 0.8.0 で対応） |

## 想定リポジトリ構成

2026-11-19 時点の実際の構成。`（空）` は `.gitkeep` だけの予定地。

```text
cardputerzero-apps/
├── CLAUDE.md
├── HANDOFF_cardputerzero.md     # 一次設計書
├── README.md / README.ja.md
├── apps/                        # アプリごとに src/・packaging/・app-builder.json・README.md
│   ├── gps-logger/              # App01 0.1.0（Python）
│   ├── lora-mesh-node/          # App02 0.1.0 レンジテスト受信（Python）＋受信確認・解析ツール（tools/）
│   ├── nfc-toolkit/             # App03（空）
│   ├── subghz-sniffer/          # App04（空）
│   ├── bsaf-client/             # App05 0.1.0（Python・Bluesky 公開 API・bots/ に Bot 定義を同梱）
│   ├── edge-ai/                 # App06（空）
│   ├── wifi-analyzer/           # App07 0.1.1（Python）
│   ├── nfc-checkpoint/          # App08（空）
│   ├── nfc-lora-auth/           # App09（空）
│   ├── sdr-receiver/            # App10 0.4.1 受信と SCOPE（Python・src/）＋uConsole 版 BCL ログ（bcl_log/）
│   ├── lan-scanner/             # App11 0.1.1（Python・data/oui.tsv.gz）
│   ├── tester/                  # App13 0.2.1（Python・CoreS3 経由の INA226・USB／BLE）
│   ├── ncir_thermometer/        # App15 0.2.0（Python・fb UI。PC 用 PoC thermometer_poc.py も残す）
│   └── stellar-map/             # App16 0.1.10（Python サイドカー＋fb UI＋HDMI 表示）
├── shared/
│   ├── fb_ui/                   # /dev/fb0 直描画・evdev 入力の共通 UI（Python）
│   ├── gnss_at6668/             # GNSS ドライバ（Cap／Grove の 5V 制御・NMEA RMC/GGA/GSA/GSV）
│   ├── mlx90614/                # NCIR（App15）の値の受信（CoreS3 経由・デモ）
│   ├── star_catalog/            # App16 の星表と投影
│   ├── compass/                 # 方位（BMM150 等）
│   ├── cores3_bridge/           # CoreS3 フロントエンドとの受信と指示（USB CDC／BLE・link.py で自動切替）
│   ├── lora_sx1262/             # SX1262 共通ドライバ（空）
│   ├── nfc_st25r3916/           # ST25R3916 共通ドライバ（空）
│   ├── rf_cc1101/               # CC1101 共通ドライバ（空）
│   ├── input_encoder/           # Chain Encoder 入力（CoreS3 経由・App16 で使用）
│   └── ui_theme/                # 共通 UI テーマ（空・配色は当面 fb_ui の THEME）
├── templates/                   # 新規アプリの雛形（rust-fb-app / rust-sdl2-app / python-sidecar-app）
├── firmware/                    # CoreS3 用（cores3-frontend / cores3-level / cores3-timer）
├── scripts/                     # pack_deb.sh（.deb 生成）・deploy.sh・setup_*.sh・uConsole 用ほか
├── assets/                      # 構成図（SVG）
└── docs/                        # 記事用資料・Cap の技適資料
```

## 技術スタック

- **言語**: 方針は Rust 第一・C フォールバック（HANDOFF §2.7.6）。ただし開発機にも実機にも aarch64 Linux 向けの Rust ビルド環境がまだ無く、**実装済みのアプリ（App01・02・05・07・10・11・13・15・16）はすべて Python**（2026-11-19 総司様の判断で例外として記録）。依存は、実績のあるライブラリなら追加してよい（2026-12-09 総司様の判断で「工場出荷イメージにあるものだけ」の方針を解除）。入れるときは Debian の公式パッケージ（apt）を優先し、`apt-get -s install` の試算でカメラ関連が巻き込まれないことを確かめる。これまでの追加は App10 の `librtlsdr0`・`rtl-sdr`、CoreS3 の BLE 試作用の `python3-bleak`
- **UI**: LVGL・SDL2 は使わない。LCD は `/dev/fb0` へ直接描画（320×170・RGB565）、キーボードは evdev（`tca8418c`）を直接読む（HANDOFF §4.2.1）。共通部品は `shared/fb_ui`（日本語は Noto Sans CJK・F/X/C/Z の単独押しもカーソル扱い）。標準ランチャー自体は LVGL 製
- **ランタイム**: `legacy-deb-only`（単体起動。`lvgl-dlopen` は不採用）。登録は `/usr/share/APPLaunch/applications/<name>.desktop`
- **パッケージ**: `scripts/pack_deb.sh apps/<app>` で `.deb` を作る（`packaging/{meta.env,build.sh,stage.sh,launcher.sh,postinst}`）。開発機に `dpkg-deb` が無いため実機上で実行する。czdev CLI（CardputerZero-AppBuilder）は使っていない
- **画面の確認**: czdev の SDL2 エミュレータは使わない。各アプリの `--headless --script "…"`（LCD とキーボードに触れずに動かして PNG を保存）と `--demo`（疑似データ）で、PC でも実機の SSH からでも確かめる
- **デプロイ**: SSH + scp で実機へ送り、実機上で `.deb` を作る。`sudo` にパスワードが要るため、`apt install` は総司様に実行してもらう
- **AppStore 登録**: 公式レジストリ（https://cardputer.cc/ ・開発者ポータル https://dev.cardputer.cc/）。本プロジェクトは非公開のローカル配布のみで、登録の予定は無い

## 開発環境

開発機は **macOS / Windows 11 の両方**を想定。今操作している環境に応じてパス・シェル構文を切り替える。

### Windows 11 開発機

- 作業パス: `g:\dev\cardputerzero-apps\`
- シェル: PowerShell 7 (pwsh) を標準、ビルド時は **MSYS2 MINGW64** シェルを使用
- **AppBuilder は MSYS2 MINGW64 で公式サポート対象**（AppBuilder の `DESKTOP_DEV.md §4` 参照）
- SDL2 等のツールチェーンは `pacman` で `mingw-w64-x86_64-SDL2` 系を導入
- クロスコンパイル: MSYS2 上で `rustup target add aarch64-unknown-linux-gnu`
- WSL2 (Ubuntu) も使用可だが、SDL2 エミュレータの表示には WSLg / X サーバが必要なため MSYS2 ネイティブが安定

### macOS 開発機

- 作業パス: `~/dev/cardputerzero-apps/`（想定）
- シェル: zsh
- SDL2 等は Homebrew で導入: `brew install sdl2 sdl2_image sdl2_mixer`
- クロスコンパイル: `rustup target add aarch64-unknown-linux-gnu`

### デバイス接続（共通）

- SSH: `ssh pi@cardputerzero.local`（2026-11-17 実機で接続確認済み。ユーザー名 `pi` は初回セットアップウィザードで設定・SSH もウィザードで有効化。2026-11-17 に Windows 開発機から公開鍵認証を設定済み。Windows では PowerShell の `ssh` を使う。Git Bash の `ssh` は鍵を使えず失敗する）
- ポート: 22

## 開発コマンド

- テスト: `python -m unittest discover -s apps/<app>/tests`（GNSS ドライバは `python shared/gnss_at6668/tests/test_nmea.py`）
- 画面の確認: `python apps/<app>/src/<main>.py --headless --script "2 down; 3 shot /tmp/a.png; 4 quit"`（`--demo` があるアプリは疑似データで PC でも動く）
- `.deb` の作成（実機上）: `bash scripts/pack_deb.sh apps/<app>` → 試算 `apt-get -s install ./apps/<app>/dist-cz/*.deb`（カメラ関連が巻き込まれないことを確認）
- 導入（総司様が実行）: `ssh -t pi@cardputerzero.local "sudo apt install ./<deb のパス>"`
- Rust の雛形（`templates/rust-*`）を使う場合のみ `cargo build` / `cargo test`。`scripts/deploy.sh` は `sudo` を使うため、そのままでは非対話で動かない

## アーキテクチャ原則

- 共通ハードウェアドライバは `shared/` 配下に集約し、各アプリは依存パッケージとして取り込む
- LCD 解像度 320×170 を前提に UI を設計（縦長レイアウト不可、横スクロールは極力避ける）
- RAM 512MB の制約下で動作させるため、大規模ライブラリの抱え込みを避ける
- エッジ AI は Q4_K_M 量子化 1B パラメータ以下のモデルを使用
- LoRa 送信は日本国内 920MHz 帯のみ、技適取得済みモジュールに限定
- NFC / Sub-GHz / Wi-Fi 解析機能は **自己所有デバイス・教育目的のみ**（HANDOFF §7 参照）

## アプリメタデータ (app-builder.json)

公式マニフェストは各アプリルートの `app-builder.json`（Launcher / AppStore 登録に必要）。
`caps` 予約語は `keyboard` / `audio` / `network` / `filesystem` / `pty` / `process`。
実例は `apps/stellar-map/`・`apps/ncir_thermometer/`。

```json
{
  "package_name": "ncir-thermometer",
  "version": "0.1.0",
  "app_name": "NCIR Thermometer",
  "bin_name": "thermometer_poc.py",
  "description": "App15 MLX90614 non-contact thermometer PoC ...",
  "runtime": "legacy-deb-only",
  "caps": ["keyboard", "filesystem"]
}
```

> ⚠️ 旧来の `app.yaml`（`com.osprey74.*` 形式）は**非公式**。HANDOFF §2.7.3 参照。ショップ掲載メタ
> （カテゴリ最大6・正方形 PNG アイコン・320×170 PNG スクショ最大6）も `app-builder.json` 側に持つ。
> `runtime`: `legacy-deb-only`（独立実行＝C/Python/Rust 等自由）／`lvgl-dlopen`（C 共有ライブラリ・LVGL 9.5）。

## エコシステム連携

- **Rindo (りんどう / サイクリングナビ)**: App 01 (`gps-logger`) からの GPX エクスポートを Rindo にインポート可能とする
- **bsaf-protocol**: App 05 (`bsaf-client`) が準拠する仕様。一次資料は `bsaf-protocol/docs/bsaf-spec-ja.md`
- **bsaf-jma-bot / bsaf-kikikuru-bot**: App 05 が受信する供給側 Bot（地震・津波・火山／気象警報）。App 05 は Bluesky の公開 API で両 Bot の投稿を読む（2026-11-30 に MQTT 主系統から変更。MQTT は Bot 側未実装のため保留）

## 日本国内法令遵守

| 項目 | 規制 | 対応 |
|---|---|---|
| LoRa 送信 | 920MHz 帯特定小電力 | Cap LoRa-1262 は工事設計認証 211-251216（総務省 DB 照合済み 2026-11-17）。**922〜923.4MHz・8 波・最大 5.0mW（≒7dBm）の範囲のみ**送信可 |
| Sub-GHz 送信 | 技適取得済み機器のみ | Cap CC1101 は工事設計認証 219-269336（315MHz 0.04mW／922〜923.4MHz のみ対象・433/868/915MHz は認証外）。当面は受信のみ運用を継続（HANDOFF §9.1） |
| NFC 書き込み | 不正アクセス禁止法 | 自己所有カードのみ |
| Wi-Fi 解析 | 電波法 (他者ネットワーク接続禁止) | 自己所有 AP のみ |
| 通信傍受 | 電波法 / 通信傍受法 | 受信のみ・内容漏洩禁止 |

> ⚠️ セキュリティ系機能の業務・対外利用については、弁護士または技術士への確認を推奨します。

## Task Management

- **task_file**: [HANDOFF_cardputerzero.md](HANDOFF_cardputerzero.md) の §9「既知の未確認事項・TODO」セクションおよび各アプリ §3 の「機能一覧」チェックボックス
- **done_marker**: `[x]`
- **progress_summary**: false（フェーズ表は実装着手時に追加検討）

## Documentation

- **docs_to_update**: `README.md` / `README.ja.md`（2026-12-07 時点の実装状況を反映済み）。アプリ単位の説明は各 `apps/<app>/README.md`
- **doc_pairs**: `README.md` ⇔ `README.ja.md`
- **primary_spec**: [HANDOFF_cardputerzero.md](HANDOFF_cardputerzero.md)（一次情報・設計書、仕様変更時はこちらを正とする）

## Versioning

- **version_files**: 各アプリの `app-builder.json`（および併存する `app.yaml`）内 `version` フィールド（アプリ単位で独立バージョニング）
- **mono_version**: false（モノレポだがアプリごとに独立バージョン）
- **cargo_lockfile**: true（Rust アプリごとに `Cargo.lock` を保持）

## CI/CD

- **cicd**: false（未整備、Kickstarter 到着・実機検証後に GitHub Actions の導入を検討）
- **cicd_platform_candidate**: GitHub Actions (Linux aarch64 クロスビルド)

## SNS

- **sns_accounts**:
  - Bluesky: `@osprey74.bsky.social`（実機到着後にアプリリリース告知予定）

## 制約事項

- **実機到着済み（2026-11-17・本体＋Cap LoRa-1262＋Cap CC1101）**: 仕様の最終確定は実機検証で行う。初回起動はセットアップウィザード（ユーザー名・ネットワーク・SSH）。Cap はホットプラグ不可、Grove/EXT の 5V 出力は既定 OFF（Settings > ExtPort）
- **⚠️ カメラ不具合（KS Update #15）の原因は Camera アプリと libcamera の版の食い違い**（2026-11-17 実機で特定）。工場出荷の組み合わせ（Camera 1.0.2＋libcamera 0.7.2+rpt20260817）を維持する。`apt upgrade` は実行しない。パッケージを入れる前に `apt-get -s install` の試算で `libcamera*`／`rpicam-apps*`／`python3-picamera2` が巻き込まれないことを確認する。KS 告知の手動手順（Camera 1.0.3）は現在は成立しない。詳細は HANDOFF §9.1「カメラ不具合の原因と対処」
- **HANDOFF_cardputerzero.md §9** に列挙された未確認事項（Grove ピンアサイン、AT6668 と gpsd の互換性等）は実機で順次検証する。Cap の技適番号と認証条件、Cap のピン対応は 2026-11-17 に確定済み（HANDOFF §1.3）
- 仕様の不整合が発生した場合は `HANDOFF_cardputerzero.md` を一次資料として更新する

## 参照ドキュメント

- [HANDOFF_cardputerzero.md](HANDOFF_cardputerzero.md) — 本プロジェクトの一次設計書
- [M5Stack CardputerZero 公式](https://shop.m5stack.com/pages/m5-cardputerzero)
- [CardputerZero-AppBuilder](https://github.com/m5stack/CardputerZero-AppBuilder)
- [CardputerZero 公式サイト（Hub / AppStore）](https://cardputer.cc/)
- [BSAF Protocol](https://github.com/osprey74/bsaf-protocol)
