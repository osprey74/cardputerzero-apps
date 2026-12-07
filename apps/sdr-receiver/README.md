# App10 SDR Receiver（`sdr-receiver`）

RTL-SDR（USB）で FM・中波・短波の放送を受信するアプリです。
画面は 320×170 のフレームバッファへ直接描きます（Python・Pillow＋numpy）。
受信だけを行い、電波の送信はしません。

uConsole で作った受信部（[`bcl_log/`](bcl_log/) の `sdr.py` と `ui.py` の RX・SCOPE 画面）を、CardputerZero に移したものです。
BCL ログ（UpNote への投稿）はまだ載せていません。`bcl_log/` は uConsole 版としてそのまま残しています。

## 画面

| 画面 | 内容 |
|---|---|
| 1 RX | バンド・周波数・局名・ゲイン・S メータ。局名は、合わせた周波数が既知局リストにあるときだけ出す（AM のみ）。S メータは、AM では局の幅（±5 kHz）の電力と雑音の床の比（S/N）、FM では帯域全体の IQ 電力で振れる。下に帯域全体の IQ 電力を dB で出す。入口が飽和すると（8 ビットの上限・下限に張り付いた値が 0.1% を超えると）`OVL` を赤で出し、2 秒保持する |
| 2 SCOPE | 上段はスペクトラム、下段はウォーターフォール。中央の縦線が同調中の周波数。幅は ±144 kHz と ±12 kHz を切り替えられる。局名があれば見出しに出す |
| 3 LIST | 既知局の一覧（周波数の順・1 周波数 1 行）。選ぶと、1800 kHz 未満は MW、それ以上は SW に切り替えて周波数を合わせ、RX へ戻る。止まっていれば受信を始める。開くと今の周波数に近い局にカーソルが来る |

## キー操作

| キー | 動作 |
|---|---|
| Z／C（←→） | 同調（FM 100 kHz・MW 9 kHz・SW 5 kHz ずつ） |
| F／X（↑↓） | 同調（上の 10 倍ずつ） |
| B | バンドの切り替え（FM → MW → SW） |
| Enter | 受信の開始・停止（起動時は自動で開始） |
| G | ゲイン（自動 → 43.9 → 38.6 → 29.7 → 19.7 dB → 自動）。バンドを選ぶと、MW・SW は 43.9 dB、FM は自動に戻る |
| W | SCOPE の幅（±144 kHz・±12 kHz） |
| Tab・1・2・3 | 画面の切り替え（Tab は RX → SCOPE → LIST の順） |
| ↑↓・←→・Enter・Esc（LIST） | 1 局ずつ選ぶ（端で反対側へ回る）・1 ページ（8 局）ずつ送る（端で止まる）・選んだ局を受信・選局せずに開く前の画面へ戻る |
| Fn＋A／S／D | 音量（スピーカー全体・ランチャーと同じ `pactl` で変更）。変えた値を見出しに 1.5 秒表示。ミュートは Fn+A でだけ解除し、ミュート中の音量キーは値だけを変える（表示は `MUTE 45%`） |
| S | 画面を PNG で保存（`~/sdr_shots/`） |
| Q | 終了 |

### Chain Encoder（CoreS3 経由）

CoreS3 を USB でつなぐと、起動時に自動で使います（無ければキーボードだけで動きます）。割り当ては uConsole 版と同じです。
RTL-SDR は USB-A、CoreS3 は左の USB-C につなぎます。コネクタが隣り合っているため、どちらかは延長ケーブルで逃がします（2026-12-07 確認・同時に動かしても受信は実時間に追いつく）。

| 操作 | RX 画面 | SCOPE 画面 | LIST 画面 |
|---|---|---|---|
| 赤を回す | 同調 | 同調 | 局を 1 つずつ選ぶ（端で反対側へ回る） |
| 青を回す | バンドの切り替え | バンドの切り替え | 1 ページずつ送る |
| 青を押す | 受信の開始・停止 | 幅の切り替え | （なし） |
| 赤を押す | SCOPE へ | LIST へ | 選んだ局を受信して RX へ |

`--no-encoder` で使わないようにできます。

## 仕組み

- librtlsdr を ctypes で直接呼びます（pyrtlsdr を使わない）。Debian の `librtlsdr0` でも、ソースから入れた rtl-sdr-blog 版でも動きます。
- 288 kHz で読みます（uConsole 版は 960 kHz）。実機の CPU では、960 kHz を numpy でフィルタにかけると 1 ブロックの処理が読み込みの間隔（約 0.1 秒）を超えたためです。帯域を絞るフィルタは RTL2832 の中で済みます。
- 復調は numpy だけで行います（scipy を使わない）。間引き FIR で 48 kHz の音声にします。FM は 75 µs のデエンファシスをかけます。AM は局の ±5 kHz だけを切り出してから包絡線を取ります。
- AM は RTL-SDR の中央に出る直流の山を避けるため、局から 60 kHz ずらして同調し、デジタルで中央へ戻します。FM は幅が 200 kHz あってずらす余地がないため、中央で受けます。
- 音声は `pacat` で PipeWire に流します。実機のスピーカー（ES8389）は PipeWire が使っていて、ALSA の `default` は HDMI を指すためです。`pacat` が無いときは `aplay`（出力先は環境変数 `SDR_APLAY_DEVICE`）を使います。
- 既知局リストは uConsole 版と同じ [`bcl_log/data/bcl_stations.yaml`](bcl_log/data/bcl_stations.yaml) を .deb に同梱して読みます（PyYAML は工場出荷のイメージに入っている）。局を足すときはこのファイルだけを直します。環境変数 `SDR_STATIONS` で別のファイルを指定できます。
- ゲインは自動と固定を切り替えられます。15 m のワイヤーアンテナでは、自動ゲインのままだと入口が飽和しました（IQ −1〜−4 dB）。AM は固定 43.9 dB で S/N が自動より 12〜14 dB 良くなり、自動では聞き取れなかった局が聞き取れました（2026-12-07 実機）。そのため MW・SW の既定は 43.9 dB です。`OVL` が出続けるときは G でゲインを下げます。
- デバイスは起動時に 1 回だけ開き、終了まで閉じません。同調は読みの合間に入れます。どちらも uConsole で RTL-SDR Blog V4 が止まった経験によるものです（HANDOFF 2026-07-08）。

## 準備（実機・初回のみ）

1. **librtlsdr** を入れます。RTL-SDR Blog V4 は、Debian の `librtlsdr0` の版によっては動きません。まず `apt-get -s install librtlsdr0 rtl-sdr` で試算し、カメラ関連が巻き込まれないことを確かめてから入れます。入れたら `rtl_test -t` を実行し、`Blog V4` と `R828D` が表示されることを確かめます。表示されないときは `scripts/setup_rtlsdr.sh`（rtl-sdr-blog 版のビルド）を使います。
2. **DVB-T ドライバの無効化**は、このパッケージが `/etc/modprobe.d/sdr-receiver-dvb.conf` を置き、導入時に読み込み済みのドライバも外します。

## 動作確認（PC・実機の SSH）

```bash
# 疑似 IQ で画面を確認（PC でも動く・音は出さない）
python3 src/sdr_receiver.py --demo --headless --script "2 shot /tmp/rx.png; 2.1 tab; 4 shot /tmp/scope.png; 5 quit"
# 実機で LCD に触れずに受信を確かめる
python3 src/sdr_receiver.py --headless --no-audio --script "3 shot /tmp/rx.png; 3.1 tab; 5 shot /tmp/scope.png; 6 quit"
# テスト（復調した音の周波数・隣の局の除去・フィルタの継ぎ目・Chain Encoder の割り当て）
python3 -m unittest discover -s tests
```

## パッケージ

```bash
bash scripts/pack_deb.sh apps/sdr-receiver        # 実機上で（リポジトリのルートから）
apt-get -s install ./apps/sdr-receiver/dist-cz/*.deb
```
