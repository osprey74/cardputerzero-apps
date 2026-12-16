// CardputerZero 入力フロントエンド (M5Stack CoreS3 / ESP32-S3)
// HANDOFF_cardputerzero.md §1.6.1 確定構成。
//
//   Port A (I2C, SDA=G2 / SCL=G1) : INA226-10A (0x41) + MLX90614 (0x5A)
//                                   ※Hub Unit U006 で 1→3 受動分岐し同居
//   Port C (UART, RX=G18 / TX=G17): Chain Encoder ×2 (デイジーチェーン)
//   USB CDC (Serial)              : 下記 JSON を 1 行/周期で CardputerZero へ送信
//
//   送信 JSON 例:
//   {"bat":{"pct":85,"chg":1,"v":4.05},
//    "ina":{"v":5.01,"i":0.123,"p":0.616},"ncir":{"t_obj":36.5,"t_amb":24.1},
//    "enc":[{"id":1,"role":"R","uid":"A1B2C3D4","cnt":12,"delta":1,"btn":0,"pc":7},
//           {"id":2,"role":"B","uid":"E5F6A7B8","cnt":-3,"delta":0,"btn":1,"pc":2}]}
//    ※ btn=前回送信から一度でも押されたら 1 / pc=押下回数の累積 (FW 0.8.0〜・15ms ごとに読む)
//    ※ id=チェーン上の位置(1始まり)・role/uid=個体識別(配線順非依存・UID で確定)
//
//   液晶 (常時表示・左右スワイプで 3 ページ切替・下部にページドット):
//     [METER] バッテリ% / 充電 / 電圧 + INA226 V/I/P 大表示 + NCIR + エンコーダ
//     [INFO ] NTP 時計 (JST) + 室温 (NCIR amb) + 天気 (気象庁 forecast JSON)
//     [SYS  ] ネットワーク詳細 (SSID/RSSI/IP/GW/MAC) + システム (uptime/heap/psram/fw)
//   ちらつき防止に M5Canvas (オフスクリーン・スプライト) へ描画し一括転送する。
//   Wi-Fi 認証情報は src/secrets.h (gitignore 済み) に記入。未設定なら INFO/SYS は
//   "not configured" を表示し JSON 送信・METER は通常動作する。

#include <M5Unified.h>
#include <Wire.h>
#include <M5Chain.h>   // Chain Encoder (Port C UART デイジーチェーン)
#include <WiFi.h>      // INFO 画面: Wi-Fi 接続 + NTP 時計
#include <WiFiMulti.h> // 複数 AP 登録 (電波の強い既知 AP に自動接続)
#include <WiFiClientSecure.h>
#include <HTTPClient.h>
#include <ArduinoJson.h>   // INFO 天気: 気象庁 forecast JSON パース
#include <Preferences.h>   // NVS: INA226 ユニット種別などの永続設定
#include <time.h>
#include <math.h>
#include <string.h>
#include <limits.h>
#include <esp_heap_caps.h>   // PSRAM 確保 (ArduinoJson allocator)
#include <NimBLEDevice.h>    // BLE 試作 (2026-12-09): USB と同じ JSON 行を BLE でも送る

// Wi-Fi 認証情報 (secrets.h は .gitignore 済み)。無ければ未設定として吸収しビルド可。
//   新形式: secrets.h で WIFI_APS を X("ssid","pass") の並びとして定義 (複数登録可)。
//   旧形式: WIFI_SSID / WIFI_PASS (単一) も後方互換でサポート。
#if __has_include("secrets.h")
  #include "secrets.h"
#endif

// ---- Port A (I2C) ----------------------------------------------------------
// ⚠️ 実機確定 (2026-06-24): Port A は SDA=G2 / SCL=G1。
//    §1.6.1 の表 (SDA=G1/SCL=G2) は誤りで、ESPHome 記述 (G2/G1) が正。
//    この順で INA226(0x41) と MLX90614(0x5A) を検出。
static constexpr int PORT_A_SDA = 2;   // G2
static constexpr int PORT_A_SCL = 1;   // G1

// ---- Port C (UART, Chain Encoder) ------------------------------------------
static constexpr int PORT_C_RX = 18;   // G18
static constexpr int PORT_C_TX = 17;   // G17
static constexpr uint32_t ENC_BAUD = 115200;

// ---- I2C アドレス (HANDOFF §1.6.1) -----------------------------------------
static constexpr uint8_t INA226_ADDR = 0x41;
static constexpr uint8_t MLX_ADDR    = 0x5A;  // MLX90614 既定

// INA226 レジスタ
static constexpr uint8_t INA_REG_CONFIG = 0x00;
static constexpr uint8_t INA_REG_BUS_V  = 0x02;
static constexpr uint8_t INA_REG_POWER  = 0x03;
static constexpr uint8_t INA_REG_CURRENT= 0x04;
static constexpr uint8_t INA_REG_CAL    = 0x05;
static constexpr uint8_t INA_REG_MFG_ID = 0xFE;  // 期待値 0x5449 (TI)
static constexpr uint8_t INA_REG_DIE_ID = 0xFF;  // 期待値 0x2260

// ---- INA226 ユニット種別 (M5 公式仕様) -------------------------------------
// 10A番と1A番は同一 INA226 チップで、違いは基板シャント値のみ。この抵抗値を
// 読めるレジスタは存在せず、Mfg/Die ID・I2Cアドレスも同一なのでチップからの
// 自動判別は不可能。→ 種別を NVS に保持し、METER 画面のタッチで切り替える。
//
// M5 公式 Product Compare より:
//   10A版: シャント 5mΩ  / ±10A / 分解能 0.32mA
//   1A版 : シャント 80mΩ / ±1A  / 分解能 32µA
//   出典: https://shop.m5stack.com/products/ina226-1a-current-voltage-power-monitor-unit
//
// CAL = 0.00512 / (Current_LSB × R_shunt) はシャント値が異なるためユニット毎に別。
//   10A: 0.00512/(0.00032 ×0.005) = 3200
//   1A : 0.00512/(0.000032×0.08 ) = 2000
// 種別を切り替えたら CAL レジスタも書き直すこと (ina226ApplyCal)。
// Config = 0x4000 | AVG<<9 | VBUSCT<<6 | VSHCT<<3 | MODE。通常は 連続(shunt+bus)/変換 1.1ms で、
// 平均回数だけ指示 (avg N) で変える。既定の平均 16 回なら 0x4527。
static constexpr int      INA_AVG_N[]     = {1, 4, 16, 64, 128};   // AVG ビット 0〜4 に対応
static constexpr int      INA_AVG_COUNT   = sizeof(INA_AVG_N) / sizeof(INA_AVG_N[0]);
static constexpr int      INA_AVG_DEFAULT = 2;                     // 16 回
static int                g_ina_avg = INA_AVG_DEFAULT;             // 現在の平均回数 (INA_AVG_N の index)
static uint16_t ina226Config() { return 0x4000 | (uint16_t(g_ina_avg) << 9) | (4 << 6) | (4 << 3) | 7; }
// 突入電流の記録用: 平均なし・シャントだけ・変換 140µs の連続 (バス電圧は測らない)。
static constexpr uint16_t INA226_CONFIG_FAST = 0x4000 | (0 << 9) | (4 << 6) | (0 << 3) | 5;

struct Ina226Unit {
  const char *name;
  uint16_t cal;        // Calibration register 値
  float current_lsb;   // A/bit
  float power_lsb;      // W/bit (= 25 × current_lsb)
};
static constexpr Ina226Unit INA226_UNITS[] = {
  { "10A", 3200, 0.00032f,  0.008f  },  // 5mΩ,  0.32mA/bit (広レンジ)
  { "1A",  2000, 0.000032f, 0.0008f },  // 80mΩ, 0.032mA/bit (高分解能)
};
static constexpr int INA226_UNIT_COUNT   = sizeof(INA226_UNITS) / sizeof(INA226_UNITS[0]);
static constexpr int INA226_UNIT_DEFAULT = 1;   // 初回起動時の既定 (1 = 1A番)

static int         g_ina_unit = INA226_UNIT_DEFAULT;  // 現在の種別 index (NVS から復元)
static Preferences g_prefs;                           // NVS 永続設定
// METER 画面のユニット種別トグルチップの描画矩形 (タッチ当たり判定に使用)。
static int16_t g_unit_btn_x = 0, g_unit_btn_y = 0, g_unit_btn_w = 0, g_unit_btn_h = 0;

// MLX90614 RAM レジスタ
static constexpr uint8_t MLX_REG_T_AMB = 0x06;
static constexpr uint8_t MLX_REG_T_OBJ = 0x07;

// 表示の向き (M5GFX: 0/1/2/3 = 90°刻み)。既定1(横) から左90°で 0 (縦 240×320)。
static constexpr uint8_t DISPLAY_ROTATION = 0;

static uint32_t g_last_send_ms = 0;
static constexpr uint32_t SEND_INTERVAL_MS = 200;  // 5Hz

static uint32_t g_last_scan_ms = 0;
static constexpr uint32_t SCAN_INTERVAL_MS = 2000;  // 2s 毎に I2C/Chain 再列挙 (配線確認用)

static uint16_t g_enc_num = 0;  // Chain バス上の Encoder ノード数 (デイジーチェーン)
static Chain chain;             // M5Chain バスマスタ (Port C UART)

// エンコーダ累積カウント (getEncoderIncValue は前回読取からの増分のみ返すため自前で積算)。
// device id は 1 始まり。十分な余裕を持って 16 ノードまで対応。
static constexpr uint16_t ENC_MAX = 16;
static int32_t g_enc_count[ENC_MAX + 1] = {0};
// ノブ押下: 送信 (5Hz) とは別に BTN_POLL_MS ごとに生値を読み、0→1 の回数を累積する。
// 送信時に 1 回読むだけだと 200ms 未満の押下を取りこぼすため (2026-11-30 実測で 10 回中 6 回)。
static constexpr uint32_t BTN_POLL_MS = 15;
static uint32_t g_last_btn_poll_ms = 0;
static uint8_t  g_enc_btn_now[ENC_MAX + 1]   = {0};  // 直近に読んだ生値
static uint8_t  g_enc_btn_latch[ENC_MAX + 1] = {0};  // 前回送信から一度でも押されたか
static uint32_t g_enc_press[ENC_MAX + 1]     = {0};  // 押下回数の累積 (JSON の "pc")

// 直近の計測値 (描画と JSON で共用)。
struct Readings {
  float ina_v, ina_i, ina_p;   // V / A / W (未取得は NAN)
  float t_obj, t_amb;          // ℃ (未取得は NAN)
  int   bat_pct;               // 0-100 (-1 unknown)
  int   bat_chg;               // -1 unknown / 0 放電 / 1 充電
  float bat_v;                 // V
  float mx, my, mz;            // 地磁気 [µT] (BMM150・未取得は NAN)。App16 星座盤の方位アライン用
  int   mag_ok;                // 1=getMag 成功 / 0=失敗
};
static Readings g_r;
static bool g_mag_available = false;   // 起動時プローブで BMM150 が使えると判定したか

// オフスクリーン描画用スプライト (ちらつき防止)。
static M5Canvas g_canvas(&M5.Display);

// ---- カラーテーマ (osprey74: ダーク基調 + シアン/グリーンのアクセント) -------
static constexpr uint16_t COL_BG     = 0x0000;  // 黒
static constexpr uint16_t COL_LABEL  = 0x8410;  // グレー (ラベル)
static constexpr uint16_t COL_VALUE  = 0xFFFF;  // 白 (値)
static constexpr uint16_t COL_ACCENT = 0x07FF;  // シアン (セクション見出し)
static constexpr uint16_t COL_OK     = 0x07E0;  // グリーン (充電/良好)
static constexpr uint16_t COL_WARN   = 0xFD20;  // オレンジ (低残量)
static constexpr uint16_t COL_DIM    = 0x4208;  // 罫線
static constexpr uint16_t COL_E1     = 0xF800;  // 赤 (Encoder 1)
static constexpr uint16_t COL_E2     = 0x349F;  // 青 (Encoder 2)
static constexpr uint16_t COL_RED    = 0xF800;  // 赤 (タイマー僅少・超過)
static constexpr uint16_t COL_TRACK  = 0x2104;  // ドーナツの経過部 (暗い溝)

// ---- Chain Encoder 個体識別 (UID ベース・配線順非依存) ----------------------
// 各 Chain ノードは STM32 固有 UID を持つ。getUID(id, UID_TYPE_4_BYTE, ...) で
// 読み出し、下表の既知 UID と突き合わせて「役割(色)」を物理位置によらず固定する。
// ※ chain.getUID() のドキュメント上、id は「チェーン上の位置 (1 始まり)」を指す。
//    id だけだとケーブル接続順を入れ替えると赤/青が入れ替わるため UID で恒久固定する。
//
// 【UID 採取手順】初回はプレースホルダ(全ゼロ)。書込み後シリアルの
//    {"log":"chain_uid","id":..,"uid":"XXXXXXXX",..} を確認し、上流(赤)・下流(青)
//    の UID を下記 uid[] に記入して再ビルド・再書込みする。
//    ゼロのままのエントリは「未設定」として突合をスキップする (誤マッチ防止)。
struct EncoderIdentity {
  uint8_t     uid[4];   // STM32 固有 UID 先頭 4 バイト (全ゼロ = 未設定)
  const char *name;     // 表示名 (色の意味)
  uint16_t    color;    // 表示色
  char        role;     // JSON 用 役割コード
};
static const EncoderIdentity ENC_IDENTITY[] = {
  // 実機採取 (2026-06-24): id=1(上流) UID=4E001B00 / id=2(下流) UID=78001C00。
  // 以後この UID で色を固定するため、ケーブル接続順を入れ替えても赤/青は不変。
  {{0x4E, 0x00, 0x1B, 0x00}, "RED",  COL_E1, 'R'},   // 物理:赤 (採取時:上流)
  {{0x78, 0x00, 0x1C, 0x00}, "BLUE", COL_E2, 'B'},   // 物理:青 (採取時:下流)
};
static constexpr size_t ENC_IDENTITY_N = sizeof(ENC_IDENTITY) / sizeof(ENC_IDENTITY[0]);

// 位置 id(1始まり) ごとの UID 採取結果と解決済み identity インデックス。
static uint8_t g_enc_uid[ENC_MAX + 1][4] = {{0}};
static bool    g_enc_uid_ok[ENC_MAX + 1] = {false};
static int8_t  g_enc_ident[ENC_MAX + 1]  = {-1};  // ENC_IDENTITY index / -1=unknown

#define FW_VERSION "0.10.1"   // 0.10.1: INA226 の挿し直しで消えた校正値を書き直す。0.10.0: 指示の受け口 (USB の行・BLE の NUS RX)・平均化の切替・突入電流の記録・LED・ブザー
// 0.9.3-ble: 送信出力を技適の範囲に下げる (BLE 0dBm・Wi-Fi 5dBm)
// 0.9.2-ble: USB の送信領域を 4096 バイトに (0.9.1 で USB の行が 255 文字前後で切れた不具合の修正)
// 0.9.1-ble: USB を読まれていなくても書き込みで待たない (Serial.setTxTimeoutMs(0))
// 0.9.0-ble: BLE 試作: USB と同じ JSON 行を BLE (NUS) でも通知。各行に通し番号 seq
// 0.8.0: ノブ押下を 15ms ごとに読み、押下回数 pc を JSON 送出 (短い押下の取りこぼし対策)

// ---- BLE 試作 (HANDOFF 2026-12-09) ------------------------------------------
// Nordic UART Service の TX (notify) で JSON 行を送り、RX (write) で 1 行の指示を受ける (0.10.0〜)。
// 1 行が MTU に収まらないことがあるので、行を (MTU-3) バイトずつに分けて通知し、受け側が '\n' までつなぐ。
// 暗号化・ペアリングはしない。近くの機器からテレメトリは見え、指示も送れる。このため受ける指示は
// 測定の設定・LED・短い音に限り、値の範囲を必ず絞る (handleCommand)。設定の保存や書き換えの指示は作らない。
static const char* BLE_NAME    = "CZ-FRONT";
static const int8_t BLE_TX_DBM  = 0;     // 技適の範囲 (bleBegin のコメント参照)
static const char* NUS_SERVICE = "6E400001-B5A3-F393-E0A9-E50E24DCCA9E";
static const char* NUS_TX      = "6E400003-B5A3-F393-E0A9-E50E24DCCA9E";
static const char* NUS_RX      = "6E400002-B5A3-F393-E0A9-E50E24DCCA9E";
// 指示の行 (USB・BLE 共通)。BLE のコールバックは別タスクなので、キューに積んで loop() で処理する。
static constexpr size_t CMD_MAX = 48;
struct CmdLine { char s[CMD_MAX]; };
static QueueHandle_t g_cmd_q = nullptr;
static void cmdPush(const char* s, size_t n) {
  CmdLine c;
  if (n >= CMD_MAX) n = CMD_MAX - 1;
  memcpy(c.s, s, n);
  c.s[n] = '\0';
  if (g_cmd_q) xQueueSend(g_cmd_q, &c, 0);       // あふれたら捨てる
}
static NimBLEServer*         g_ble_srv = nullptr;
static NimBLECharacteristic* g_ble_tx  = nullptr;
static volatile uint16_t     g_ble_mtu = 23;      // 交渉後の ATT MTU (既定 23)
static volatile bool         g_ble_conn = false;
static uint32_t              g_ble_fail = 0;      // notify に失敗したチャンク数 (試作の記録用)
static uint32_t              g_seq = 0;           // 送った JSON 行の通し番号 (USB と BLE で同じ値)
static const esp_power_level_t BLE_TX_LEVEL = ESP_PWR_LVL_N0;   // 0dBm (BLE_TX_DBM と同じ値)

// 広告・スキャン・接続開始・既定の出力を BLE_TX_LEVEL にし、読み直して確かめる。
static bool bleLimitTx() {
  static const esp_ble_enhanced_power_type_t kTypes[] = {
    ESP_BLE_ENHANCED_PWR_TYPE_DEFAULT, ESP_BLE_ENHANCED_PWR_TYPE_ADV,
    ESP_BLE_ENHANCED_PWR_TYPE_SCAN,    ESP_BLE_ENHANCED_PWR_TYPE_INIT };
  bool ok = true;
  int  got[4];
  for (int i = 0; i < 4; i++)
    if (esp_ble_tx_power_set_enhanced(kTypes[i], 0, BLE_TX_LEVEL) != ESP_OK) ok = false;
  // 旧 API でも同じ値を設定する (2 つの API で「既定」の読み値が食い違ったため)
  const esp_ble_power_type_t kLegacy[] = {
    ESP_BLE_PWR_TYPE_DEFAULT, ESP_BLE_PWR_TYPE_ADV, ESP_BLE_PWR_TYPE_SCAN };
  for (auto t : kLegacy)
    if (esp_ble_tx_power_set(t, BLE_TX_LEVEL) != ESP_OK) ok = false;
  for (int i = 0; i < 4; i++) {
    got[i] = (int)esp_ble_tx_power_get_enhanced(kTypes[i], 0);
    if (got[i] < 0 || got[i] > (int)BLE_TX_LEVEL) ok = false;
  }
  Serial.printf("{\"log\":\"ble\",\"ev\":\"txpower\",\"want\":%d,\"def\":%d,\"adv\":%d,"
                "\"scan\":%d,\"init\":%d,\"legacy_def\":%d,\"ok\":%s}\n",
                (int)BLE_TX_LEVEL, got[0], got[1], got[2], got[3],
                (int)esp_ble_tx_power_get(ESP_BLE_PWR_TYPE_DEFAULT), ok ? "true" : "false");
  return ok;
}

class BleServerCB : public NimBLEServerCallbacks {
  void onConnect(NimBLEServer* s, NimBLEConnInfo& info) override {
    // 接続ごとの出力を下げて確かめる。下げられなければ切断する (電波を出し続けない)。
    const uint16_t h = info.getConnHandle();
    esp_ble_tx_power_set_enhanced(ESP_BLE_ENHANCED_PWR_TYPE_CONN, h, BLE_TX_LEVEL);
    const int lv = (int)esp_ble_tx_power_get_enhanced(ESP_BLE_ENHANCED_PWR_TYPE_CONN, h);
    Serial.printf("{\"log\":\"ble\",\"ev\":\"conn_txpower\",\"handle\":%u,\"level\":%d}\n", h, lv);
    if (lv < 0 || lv > (int)BLE_TX_LEVEL) {
      Serial.println("{\"log\":\"ble\",\"ev\":\"drop\",\"reason\":\"txpower\"}");
      s->disconnect(h);
      return;
    }
    g_ble_conn = true;
    // 監視タイムアウトを 4 秒に広げる。初期値（受け側 BlueZ の既定）では接続の約 1 秒後に
    // 理由 520（HCI 接続タイムアウト）で切れていた（2026-12-09）。間隔 15〜30ms・レイテンシ 0。
    s->updateConnParams(info.getConnHandle(), 12, 24, 0, 400);
    Serial.printf("{\"log\":\"ble\",\"ev\":\"conn\",\"itvl\":%u,\"tmo\":%u}\n",
                  info.getConnInterval(), info.getConnTimeout());
  }
  void onConnParamsUpdate(NimBLEConnInfo& info) override {
    Serial.printf("{\"log\":\"ble\",\"ev\":\"params\",\"itvl\":%u,\"tmo\":%u}\n",
                  info.getConnInterval(), info.getConnTimeout());
  }
  void onDisconnect(NimBLEServer* s, NimBLEConnInfo& info, int reason) override {
    g_ble_conn = false;
    g_ble_mtu = 23;
    Serial.printf("{\"log\":\"ble\",\"ev\":\"disc\",\"reason\":%d}\n", reason);
    NimBLEDevice::startAdvertising();
  }
  void onMTUChange(uint16_t mtu, NimBLEConnInfo& info) override {
    g_ble_mtu = mtu;
    Serial.printf("{\"log\":\"ble\",\"ev\":\"mtu\",\"mtu\":%u}\n", mtu);
  }
};

// RX に書かれたバイト列を改行で区切り、行ごとにキューへ積む。
class BleRxCB : public NimBLECharacteristicCallbacks {
  void onWrite(NimBLECharacteristic* c, NimBLEConnInfo& info) override {
    static char   line[CMD_MAX];
    static size_t len = 0;
    const std::string v = c->getValue();
    for (char ch : v) {
      if (ch == '\n' || ch == '\r') { if (len) cmdPush(line, len); len = 0; }
      else if (len < CMD_MAX - 1)   line[len++] = ch;
      else                          len = 0;      // 長すぎる行は捨てる
    }
  }
};

static void bleBegin() {
  NimBLEDevice::init(BLE_NAME);
  // 技適 (219-239073) の BLE は 1.5mW・上限 +20% (1.8mW)。ESP32-S3 の既定 +9dBm (約 8mW)
  // は超えるため 0dBm (1.0mW) に下げる。ESP32-S3 は 3dB 刻みで、+3dBm (2.0mW) は上限超え。
  // 下げられなかったときは電波を出さない (広告を始めない)。
  // NimBLEDevice::setPower() の後の getPower() が +9dBm のままだったため (2026-12-09)、
  // Espressif の拡張 API で種類ごとに設定し、種類ごとに読み直して確かめる。
  // 接続中の出力は接続ごとに BleServerCB::onConnect で設定する。
  if (!bleLimitTx()) {
    Serial.println("{\"log\":\"ble\",\"ev\":\"disabled\",\"reason\":\"txpower\"}");
    return;
  }
  NimBLEDevice::setMTU(517);
  g_ble_srv = NimBLEDevice::createServer();
  g_ble_srv->setCallbacks(new BleServerCB());
  NimBLEService* svc = g_ble_srv->createService(NUS_SERVICE);
  g_ble_tx = svc->createCharacteristic(NUS_TX, NIMBLE_PROPERTY::NOTIFY);
  NimBLECharacteristic* rx = svc->createCharacteristic(NUS_RX, NIMBLE_PROPERTY::WRITE | NIMBLE_PROPERTY::WRITE_NR);
  rx->setCallbacks(new BleRxCB());
  // NimBLE 2.x ではサービスはサーバーの開始 (広告の開始) と同時に始まる
  NimBLEAdvertising* adv = NimBLEDevice::getAdvertising();
  adv->setName(BLE_NAME);
  adv->addServiceUUID(NUS_SERVICE);
  adv->enableScanResponse(true);
  adv->start();
  Serial.printf("{\"log\":\"ble\",\"ev\":\"adv\",\"name\":\"%s\"}\n", BLE_NAME);
}

// 1 行 (改行付き) を MTU-3 バイトずつ通知する。つながっていなければ何もしない。
static void bleSendLine(const char* line, size_t len) {
  if (!g_ble_conn || g_ble_tx == nullptr || g_ble_srv->getConnectedCount() == 0) return;
  size_t chunk = (size_t)g_ble_mtu > 3 ? (size_t)g_ble_mtu - 3 : 20;
  if (chunk > 509) chunk = 509;
  for (size_t off = 0; off < len; off += chunk) {
    size_t n = (len - off < chunk) ? len - off : chunk;
    if (!g_ble_tx->notify((const uint8_t*)line + off, n)) g_ble_fail++;
  }
}

// ---- IMU 水準器・下げ振り (内蔵 BMI270) ------------------------------------
// 単体アプリ firmware/cores3-level と同じ角度ロジック。協働中も CoreS3 画面の
// スワイプで LEVEL / PLUMB を呼び出せるよう本フロントエンドにページとして統合。
// ⚠️ 軸符号は cores3-level で実機確定済み (ACC_SIGN_Y=-1 / EDGE_SIGN_*=+1)。
static constexpr float R2D           = 57.29578f;
static constexpr float ACCEL_ALPHA   = 0.20f;   // 加速度の指数移動平均係数
static constexpr float LEVEL_TOL_DEG = 0.5f;    // 「水平」判定の許容角 [deg]
static constexpr float BUBBLE_FS_DEG = 20.0f;   // 気泡が円の縁に達する傾き [deg]
static constexpr float ACC_SIGN_X = +1.0f;
static constexpr float ACC_SIGN_Y = -1.0f;      // 前後反転 (実機確定)
static constexpr float ACC_SIGN_Z = +1.0f;
static constexpr float EDGE_SIGN_A = +1.0f;     // EDGE/PLUMB 左右
static constexpr float EDGE_SIGN_B = +1.0f;     // EDGE 画面法線
static float g_fax = 0, g_fay = 0, g_faz = 1.0f;   // 平滑化済み加速度 (G)
static float g_angX = 0, g_angY = 0, g_tilt = 0;   // FLAT 左右/前後/合成傾斜 [deg]
static float g_edgeA = 0, g_edgeB = 0;             // EDGE(縦置き) 左右/法線 [deg]
static bool  g_relative = false;                   // タップでゼロ点トグル (LEVEL/PLUMB)
static float g_offX = 0, g_offY = 0, g_offA = 0, g_offB = 0;

// ---- セミナー・カウントダウンタイマー (TIMER ページ) -----------------------
// プリセット時間を選び、ドーナツ円グラフが 12 時から時計回りに減少。中央に
// 残り時間(大)+経過時間(小)を併記。0 到達後は超過を +MM:SS でカウントアップ。
// TIMER ページ表示中は省電力のため Wi-Fi/I2C を停止し、他ページへ戻すと再接続する
// (updateRadioForPage / netTask の g_radio_off を参照)。
static const int PRESET_MIN[]      = {5, 15, 30, 45, 60, 90, 100, 120};  // プリセット [分]
static constexpr int PRESET_COUNT   = sizeof(PRESET_MIN) / sizeof(PRESET_MIN[0]);
static constexpr int PRESET_DEFAULT = 5;   // 既定インデックス (= 90 分)
enum TimerState { TM_SETUP = 0, TM_RUNNING, TM_PAUSED, TM_DONE, TM_CONFIRM, TM_MENU };
static int      g_tm_state   = TM_SETUP;
static int      g_tm_preset  = PRESET_DEFAULT;  // 選択中プリセットのインデックス
static uint32_t g_tm_total_ms  = 0;   // 設定総時間 [ms]
static uint32_t g_tm_start_ms  = 0;   // 計測開始時刻 (millis)
static uint32_t g_tm_paused_at = 0;   // 一時停止に入った時刻 (millis)
static uint32_t g_tm_paused_acc = 0;  // 累積の一時停止時間 [ms]

// ---- 画面ページ (左右スワイプで切替) ---------------------------------------
enum Page { PAGE_METER = 0, PAGE_INFO, PAGE_SYS, PAGE_LEVEL, PAGE_PLUMB, PAGE_TIMER, PAGE_COUNT };
static const char *PAGE_NAME[PAGE_COUNT] = {"METER", "INFO", "SYS", "LEVEL", "PLUMB", "TIMER"};
static int  g_page = PAGE_METER;
static bool g_redraw = true;                 // ページ切替直後など即時再描画フラグ
static constexpr int SWIPE_THRESHOLD = 50;   // スワイプと判定する水平移動量 [px]

// ---- ページメニュー (左上 ≡ ボタン / エンコーダで開閉・選択) ----------------
// ページ数が増え左右スワイプの逐次送りが面倒なため、ラベル付きの縦リストから
// 直接ジャンプできるオーバーレイを用意。開く=左上 ≡ ボタンのタップ、または
// Chain Encoder(id=1) の押下。選ぶ=行タップ / エンコーダ回転で選び押下で確定。
static bool g_menu_open   = false;
static int  g_menu_cursor = 0;               // メニュー内の選択行 (ページ index)
// 上部タイトルバー (全幅・高さ BAR_H)。≡ とページ名を表示し、ここをタップで開閉。
// バーは各ページ描画の最後に上書きするので、上部 BAR_H px は一律「予約領域」になる。
static constexpr int BAR_H = 24;
// ナビ用エンコーダ (id=1) の押下エッジ検出用。
static constexpr uint16_t NAV_ENC_ID = 1;
static uint8_t g_nav_btn_prev = 0;
// セクション末尾テキストの下端から次セクション見出しまでの余白 [px]。
// METER (INA→NCIR / NCIR→ENC) が 12px なので全ページこれに揃える。
// 各セクション最終行の増分 = テキスト高(8×サイズ) + SEC_GAP とする。
static constexpr int SEC_GAP = 12;

// ---- Wi-Fi / NTP (INFO 画面) -----------------------------------------------
// WiFiMulti に登録された AP のうち電波の強い既知 AP へ自動接続。AP が 1 つも
// 無ければ Wi-Fi 機能は無効 (g_wifi_configured=false)。
static WiFiMulti wifiMulti;
static bool     g_wifi_configured = false;   // setup で登録 AP 数 > 0 なら true

// 技適 (219-239073) の Wi-Fi は 0.5mW/MHz (11b/g)・0.3mW/MHz (11n)、上限 +20%。
// ESP32-S3 の既定の最大 20dBm (100mW) は超えるため 5dBm (約 3mW) に抑える。
// Wi-Fi ドライバを起動した後 (WiFi.mode(WIFI_STA) の後) でないと効かないため、
// スキャン・接続の前に毎回かけ直す。
static const wifi_power_t WIFI_TX_LIMIT = WIFI_POWER_5dBm;
// 戻り値: 出力が上限以下だと確かめられたら true (Wi-Fi 停止中も true)。
static bool wifiLimitTx() {
  if (WiFi.getMode() == WIFI_OFF) return true;
  if (WiFi.getTxPower() > WIFI_TX_LIMIT) WiFi.setTxPower(WIFI_TX_LIMIT);
  return WiFi.getTxPower() <= WIFI_TX_LIMIT;
}
enum WifiState { WIFI_OFF_STATE = 0, WIFI_CONNECTING, WIFI_CONNECTED_NO_NTP, WIFI_NTP_OK };
static int      g_wifi_state = WIFI_OFF_STATE;
static bool     g_ntp_started = false;
// TIMER ページ表示中は true。省電力のため Wi-Fi(core0/netTask)と I2C(core1/loop)を停止する。
// loop の updateRadioForPage が I2C を、netTask が Wi-Fi を、それぞれこのフラグを見て切替える。
static volatile bool g_radio_off = false;

// secrets.h の AP 群を WiFiMulti に登録し、登録数を返す。
// 新形式 WIFI_APS (X-macro) を優先、無ければ旧形式 WIFI_SSID を 1 件登録。
static int wifiRegisterAPs() {
  int n = 0;
#ifdef WIFI_APS
  #define X(ssid, pass) do { wifiMulti.addAP(ssid, pass); n++; } while (0);
  WIFI_APS
  #undef X
#elif defined(WIFI_SSID)
  if (sizeof(WIFI_SSID) > 1) { wifiMulti.addAP(WIFI_SSID, WIFI_PASS); n++; }
#endif
  return n;
}

// ---- 天気 (気象庁 forecast JSON・INFO 画面) --------------------------------
// area=016000 (石狩・空知・後志 / 札幌管区)。API キー不要・HTTPS。
#define WX_AREA "016000"
#define WX_PLACE "Sapporo"
static constexpr uint32_t WX_INTERVAL_MS = 30UL * 60 * 1000;  // 30 分毎に更新
struct WeatherDay {
  char cat[8];   // "Sunny"/"Cloudy"/"Rain"/"Snow"/"-"
  int  tmax, tmin;   // ℃ (INT_MIN = 無し)
  int  pop;          // 降水確率 % (-1 = 無し)
};
static bool        g_wx_ok = false;
static WeatherDay  g_wx_today = {"-", INT_MIN, INT_MIN, -1};
static WeatherDay  g_wx_tom   = {"-", INT_MIN, INT_MIN, -1};
static int         g_wx_now_temp = INT_MIN;   // 直近気温
static uint32_t    g_wx_last_ms = 0;
static char        g_wx_upd[6] = "--:--";     // 取得時刻 HH:MM

// ArduinoJson を PSRAM に確保する Allocator (本体ヒープを圧迫しない)。
struct PsramAllocator : ArduinoJson::Allocator {
  void *allocate(size_t n) override { return heap_caps_malloc(n, MALLOC_CAP_SPIRAM); }
  void  deallocate(void *p) override { heap_caps_free(p); }
  void *reallocate(void *p, size_t n) override {
    return heap_caps_realloc(p, n, MALLOC_CAP_SPIRAM);
  }
};

// ---------------------------------------------------------------------------
// I2C 低レベル
// ---------------------------------------------------------------------------

// 16bit ワード読み出し (MSB first / INA226 等)。成功時 true。
static bool readWord16(uint8_t addr, uint8_t reg, uint16_t &out) {
  Wire.beginTransmission(addr);
  Wire.write(reg);
  if (Wire.endTransmission(false) != 0) return false;  // repeated start
  if (Wire.requestFrom((int)addr, 2) != 2) return false;
  uint8_t hi = Wire.read();
  uint8_t lo = Wire.read();
  out = (uint16_t(hi) << 8) | lo;
  return true;
}

// MLX90614 は SMBus (LSB first, PEC 付き)。ここでは PEC 未検証の簡易読み。
static bool readWordLE(uint8_t addr, uint8_t reg, uint16_t &out) {
  Wire.beginTransmission(addr);
  Wire.write(reg);
  if (Wire.endTransmission(false) != 0) return false;
  if (Wire.requestFrom((int)addr, 3) != 3) return false;  // lo, hi, pec
  uint8_t lo = Wire.read();
  uint8_t hi = Wire.read();
  (void)Wire.read();  // PEC (TODO: 検証)
  out = (uint16_t(hi) << 8) | lo;
  return true;
}

// 16bit ワード書込み (MSB first / INA226 等)。成功時 true。
static bool writeWord16(uint8_t addr, uint8_t reg, uint16_t val) {
  Wire.beginTransmission(addr);
  Wire.write(reg);
  Wire.write(uint8_t(val >> 8));
  Wire.write(uint8_t(val & 0xFF));
  return Wire.endTransmission() == 0;
}

// INA226 を初期化 (Config + Calibration 書込み)。Mfg/Die ID を確認ログ出力。
static void ina226Init() {
  uint16_t mfg = 0, die = 0;
  readWord16(INA226_ADDR, INA_REG_MFG_ID, mfg);
  readWord16(INA226_ADDR, INA_REG_DIE_ID, die);
  bool ok_cfg = writeWord16(INA226_ADDR, INA_REG_CONFIG, ina226Config());
  bool ok_cal = writeWord16(INA226_ADDR, INA_REG_CAL, INA226_UNITS[g_ina_unit].cal);
  Serial.printf("{\"log\":\"ina226_init\",\"unit\":\"%s\",\"mfg_id\":\"0x%04X\",\"die_id\":\"0x%04X\","
                "\"cfg_ok\":%d,\"cal_ok\":%d}\n",
                INA226_UNITS[g_ina_unit].name, mfg, die, ok_cfg ? 1 : 0, ok_cal ? 1 : 0);
}

// USB と BLE の両方へ 1 行送る (buf は len+1 バイト以上あること)。
static void emitLine(char* buf, int len) {
  Serial.println(buf);
  buf[len] = '\n';
  bleSendLine(buf, len + 1);
  buf[len] = '\0';
}

// ---- 突入電流の記録 (0.10.0〜) ----------------------------------------------
// 指示 "cap arm <mA>" で待機に入り、専用タスクが INA226 の電流レジスタだけを続けて読む。
// 大きさがしきい値以上になったら、その前 CAP_PRE 個と、その後 CAP_POST_US の間を記録して送る。
// 待機中と記録中は、loop() 側の I2C (INA226・MLX90614・バスの列挙) を止める。
// I2C は 100kHz のまま (同じバスの MLX90614 が 100kHz までのため)。読む速さは実測で決まり、
// 平均の間隔 dt_us と最大の間隔 gap_us を結果に付ける。
enum CapState { CAP_IDLE = 0, CAP_ARMED, CAP_REC, CAP_DONE };
static constexpr int      CAP_MAX     = 1000;     // 記録する点数の上限
static constexpr int      CAP_PRE     = 64;       // しきい値を超える前に残す点数
static constexpr uint32_t CAP_POST_US = 225000;   // しきい値を超えてから記録する時間
static constexpr int      CAP_CHUNK   = 80;       // 1 行で送る点数
static volatile int  g_cap_state  = CAP_IDLE;
static volatile bool g_cap_cancel = false;
static int16_t  g_cap_buf[CAP_MAX];               // 電流レジスタの生値 (×current_lsb で A)
static volatile int g_cap_n = 0;
static int      g_cap_pre = 0, g_cap_unit = 0;
static uint32_t g_cap_dt_us = 0, g_cap_gap_us = 0, g_cap_id = 0;
static float    g_cap_thr = 0.05f;                // しきい値 [A]
static volatile int g_cap_send_off = -1;          // 送出の進み (-1=送っていない / 0=見出しから)
static uint32_t g_cap_last_send_ms = 0;

static void capTask(void*) {
  static int16_t ring[CAP_PRE];
  for (;;) {
    if (g_cap_state != CAP_ARMED) { vTaskDelay(pdMS_TO_TICKS(10)); continue; }
    const float lsb = INA226_UNITS[g_ina_unit].current_lsb;
    long thr = lroundf(g_cap_thr / lsb);
    if (thr < 2) thr = 2;
    if (thr > 32767) thr = 32767;
    writeWord16(INA226_ADDR, INA_REG_CONFIG, INA226_CONFIG_FAST);
    vTaskDelay(pdMS_TO_TICKS(2));
    Wire.beginTransmission(INA226_ADDR);          // 読むレジスタを電流に固定 (以後は読むだけ)
    Wire.write(INA_REG_CURRENT);
    Wire.endTransmission();
    int ri = 0, rc = 0, n = 0, fails = 0;
    bool trig = false, err = false;
    uint32_t t_trig = 0, t_prev = 0, gap = 0;
    while (!g_cap_cancel) {
      if (Wire.requestFrom((int)INA226_ADDR, 2) != 2) {
        if (++fails > 50) { err = true; break; }
        vTaskDelay(1);
        continue;
      }
      const uint8_t hi = Wire.read(), lo = Wire.read();
      const int16_t v = int16_t((uint16_t(hi) << 8) | lo);
      const uint32_t t = micros();
      if (!trig) {
        ring[ri] = v; ri = (ri + 1) % CAP_PRE; if (rc < CAP_PRE) rc++;
        if (abs((int)v) >= thr) {
          trig = true;
          g_cap_state = CAP_REC;
          for (int k = 0; k < rc; k++) g_cap_buf[n++] = ring[(ri - rc + k + CAP_PRE) % CAP_PRE];
          g_cap_pre = rc - 1;                     // 最後の 1 点がしきい値を超えた点
          t_trig = t_prev = t;
        }
      } else {
        if (t - t_prev > gap) gap = t - t_prev;
        t_prev = t;
        g_cap_buf[n++] = v;
        if (n >= CAP_MAX || t - t_trig >= CAP_POST_US) break;
      }
    }
    writeWord16(INA226_ADDR, INA_REG_CONFIG, ina226Config());   // 通常の設定へ戻す
    if (trig && !g_cap_cancel && !err) {
      const int post = n - g_cap_pre - 1;
      g_cap_dt_us  = post > 0 ? (t_prev - t_trig) / post : 0;
      g_cap_gap_us = gap;
      g_cap_unit   = g_ina_unit;
      g_cap_n      = n;
      g_cap_id++;
      g_cap_send_off = 0;
      g_cap_state  = CAP_DONE;
    } else {
      if (err) Serial.println("{\"log\":\"cap\",\"ev\":\"error\",\"reason\":\"i2c\"}");
      g_cap_state = CAP_IDLE;
    }
    g_cap_cancel = false;
  }
}

static bool capActive() { return g_cap_state == CAP_ARMED || g_cap_state == CAP_REC; }

// 記録の結果を 1 回に 1 行ずつ送る (見出し → データ → 終わり)。USB の送信領域 (4096B) と BLE の
// 通知をあふれさせないよう、行を短くし、間隔を空ける。
static void capSendNext(uint32_t now) {
  if (g_cap_send_off < 0 || now - g_cap_last_send_ms < 30) return;
  g_cap_last_send_ms = now;
  static char buf[700];
  int len;
  const int n = g_cap_n;
  if (g_cap_send_off == 0) {
    int peak = 0;
    for (int k = 0; k < n; k++) if (abs((int)g_cap_buf[k]) > abs(peak)) peak = g_cap_buf[k];
    len = snprintf(buf, sizeof(buf),
                   "{\"log\":\"cap\",\"ev\":\"head\",\"id\":%lu,\"unit\":\"%s\",\"lsb\":%.6f,\"dt_us\":%lu,"
                   "\"gap_us\":%lu,\"pre\":%d,\"n\":%d,\"thr\":%.4f,\"peak\":%.4f}",
                   (unsigned long)g_cap_id, INA226_UNITS[g_cap_unit].name,
                   INA226_UNITS[g_cap_unit].current_lsb, (unsigned long)g_cap_dt_us,
                   (unsigned long)g_cap_gap_us, g_cap_pre, n, g_cap_thr,
                   peak * INA226_UNITS[g_cap_unit].current_lsb);
    emitLine(buf, len);
    g_cap_send_off = 1;
    return;
  }
  const int off = g_cap_send_off - 1;
  if (off >= n) {
    len = snprintf(buf, sizeof(buf), "{\"log\":\"cap\",\"ev\":\"end\",\"id\":%lu,\"n\":%d}",
                   (unsigned long)g_cap_id, n);
    emitLine(buf, len);
    g_cap_send_off = -1;
    return;
  }
  len = snprintf(buf, sizeof(buf), "{\"log\":\"cap\",\"ev\":\"data\",\"id\":%lu,\"off\":%d,\"d\":[",
                 (unsigned long)g_cap_id, off);
  int k = off;
  for (; k < n && k < off + CAP_CHUNK; k++)
    len += snprintf(buf + len, sizeof(buf) - len, "%s%d", k > off ? "," : "", (int)g_cap_buf[k]);
  len += snprintf(buf + len, sizeof(buf) - len, "]}");
  emitLine(buf, len);
  g_cap_send_off = k + 1;
}

// ---- 指示の処理 (USB の行・BLE の RX) ----------------------------------------
// 受ける指示 (どれも値の範囲を絞る。設定は保存しない):
//   avg <1|4|16|64|128>        INA226 の平均回数
//   cap arm <mA> / cap off / cap send   突入電流の記録の待機・中止・結果の送り直し
//   led <R|B|*> <RRGGBB>       Chain Encoder の LED (役割で指定)
//   beep <Hz> <ms>             スピーカーで短い音
static void handleCommand(char* line) {
  char* save = nullptr;
  const char* cmd = strtok_r(line, " \t", &save);
  const char* a1  = strtok_r(nullptr, " \t", &save);
  const char* a2  = strtok_r(nullptr, " \t", &save);
  if (!cmd) return;
  bool ok = false;
  if (!strcmp(cmd, "avg") && a1) {
    const int want = atoi(a1);
    for (int k = 0; k < INA_AVG_COUNT; k++) {
      if (INA_AVG_N[k] != want) continue;
      g_ina_avg = k;
      if (!capActive() && !g_radio_off) writeWord16(INA226_ADDR, INA_REG_CONFIG, ina226Config());
      ok = true;
    }
  } else if (!strcmp(cmd, "cap") && a1) {
    if (!strcmp(a1, "arm") && !g_radio_off) {
      float ma = a2 ? atof(a2) : 50.0f;
      if (ma < 1.0f) ma = 1.0f;
      if (ma > 10000.0f) ma = 10000.0f;
      if (!capActive()) {
        g_cap_thr = ma / 1000.0f;
        g_cap_send_off = -1;
        g_cap_cancel = false;
        g_cap_state = CAP_ARMED;
      }
      ok = true;
    } else if (!strcmp(a1, "off")) {
      if (capActive()) g_cap_cancel = true;
      else             g_cap_state = CAP_IDLE;
      g_cap_send_off = -1;
      ok = true;
    } else if (!strcmp(a1, "send")) {
      if (g_cap_state == CAP_DONE && g_cap_n > 0) { g_cap_send_off = 0; ok = true; }
    }
  } else if (!strcmp(cmd, "led") && a1 && a2 && strlen(a2) == 6) {
    const unsigned long c = strtoul(a2, nullptr, 16);
    uint8_t rgb[3] = { uint8_t(c >> 16), uint8_t(c >> 8), uint8_t(c) };
    for (uint16_t id = 1; id <= g_enc_num && id <= ENC_MAX; id++) {
      const char role = (g_enc_ident[id] >= 0) ? ENC_IDENTITY[g_enc_ident[id]].role : '?';
      if (a1[0] != '*' && a1[0] != role) continue;
      uint8_t op = 0;
      if (chain.setRGBValue(id, 0, 1, rgb, 3, &op, 30) == CHAIN_OK) ok = true;
    }
  } else if (!strcmp(cmd, "beep")) {
    int hz = a1 ? atoi(a1) : 2000, ms = a2 ? atoi(a2) : 80;
    if (hz < 200) hz = 200;
    if (hz > 5000) hz = 5000;
    if (ms < 10) ms = 10;
    if (ms > 500) ms = 500;
    M5.Speaker.tone(hz, ms);
    ok = true;
  }
  Serial.printf("{\"log\":\"cmd\",\"cmd\":\"%s\",\"ok\":%d}\n", cmd, ok ? 1 : 0);
}

// USB の受信を行に区切ってキューへ積み、キューの指示を順に処理する。
static void pollCommands() {
  static char   line[CMD_MAX];
  static size_t len = 0;
  while (Serial.available() > 0) {
    const char ch = (char)Serial.read();
    if (ch == '\n' || ch == '\r') { if (len) cmdPush(line, len); len = 0; }
    else if (len < CMD_MAX - 1)   line[len++] = ch;
    else                          len = 0;
  }
  CmdLine c;
  while (g_cmd_q && xQueueReceive(g_cmd_q, &c, 0) == pdTRUE) handleCommand(c.s);
}

// 指定ピンで I2C を初期化しバスを列挙。検出数を返す。
static int i2cScanOn(int sda, int scl) {
  Wire.end();
  delay(5);
  Wire.begin(sda, scl, 100000);
  Serial.printf("{\"log\":\"i2c_scan\",\"sda\":%d,\"scl\":%d,\"found\":[", sda, scl);
  int n = 0;
  for (uint8_t a = 0x08; a < 0x78; a++) {
    Wire.beginTransmission(a);
    if (Wire.endTransmission() == 0) {
      if (n) Serial.print(",");
      Serial.printf("\"0x%02X\"", a);
      n++;
    }
  }
  Serial.printf("],\"count\":%d}\n", n);
  return n;
}

// 指定位置 id の Chain ノードから 4 バイト UID を読み出す。成功時 true。
static bool getEncoderUID4(uint16_t id, uint8_t out[4]) {
  uint8_t op = 0;
  return chain.getUID(id, UID_TYPE_4_BYTE, out, 4, &op) == CHAIN_OK && op == 1;
}

// UID を既知テーブルと突合し identity インデックスを返す。未設定(全ゼロ)entry は無視。
static int8_t resolveIdentity(const uint8_t uid[4]) {
  for (size_t i = 0; i < ENC_IDENTITY_N; i++) {
    const uint8_t *u = ENC_IDENTITY[i].uid;
    if ((u[0] | u[1] | u[2] | u[3]) == 0) continue;  // 未設定 (プレースホルダ)
    if (memcmp(u, uid, 4) == 0) return (int8_t)i;
  }
  return -1;
}

// ---------------------------------------------------------------------------
// セミナータイマー ロジック (TIMER ページ)
// ---------------------------------------------------------------------------

// 経過時間 [ms] (一時停止分を除外)。RUNNING/PAUSED/DONE で有効。
static uint32_t tmElapsedMs() {
  uint32_t base = g_tm_start_ms + g_tm_paused_acc;
  uint32_t now  = (g_tm_state == TM_PAUSED) ? g_tm_paused_at : millis();
  return (now >= base) ? (now - base) : 0;
}

// 残り時間 [ms] (符号付き: 負なら超過)。
static long tmRemainingMs() {
  return (long)g_tm_total_ms - (long)tmElapsedMs();
}

// 秒数を "MM:SS" または 1 時間以上なら "H:MM:SS" に整形する。
static void tmFmt(long sec, char *buf, size_t n) {
  if (sec < 0) sec = 0;
  long h = sec / 3600, m = (sec % 3600) / 60, s = sec % 60;
  if (h > 0) snprintf(buf, n, "%ld:%02ld:%02ld", h, m, s);
  else       snprintf(buf, n, "%02ld:%02ld", m, s);
}

static void tmStart() {
  g_tm_total_ms   = (uint32_t)PRESET_MIN[g_tm_preset] * 60u * 1000u;
  g_tm_start_ms   = millis();
  g_tm_paused_acc = 0;
  g_tm_state      = TM_RUNNING;
}
static void tmPause()  { g_tm_paused_at = millis(); g_tm_state = TM_PAUSED; }
static void tmResume() { g_tm_paused_acc += (millis() - g_tm_paused_at); g_tm_state = TM_RUNNING; }
static void tmReset()  { g_tm_state = TM_SETUP; }
static void tmSavePreset() { g_prefs.putInt("tm_preset", g_tm_preset); }

// ---------------------------------------------------------------------------
// 描画ヘルパ
// ---------------------------------------------------------------------------

// バッテリーアイコン (端子付き) + 残量塗り。x,y は左上。w×h は本体サイズ。
static void drawBatteryIcon(int x, int y, int w, int h, int pct, bool charging) {
  uint16_t border = charging ? COL_OK : (pct >= 0 && pct < 20 ? COL_WARN : COL_VALUE);
  g_canvas.drawRect(x, y, w, h, border);
  g_canvas.fillRect(x + w, y + h / 3, 3, h / 3, border);  // +端子
  if (pct >= 0) {
    int fillw = (w - 4) * pct / 100;
    if (fillw < 0) fillw = 0;
    uint16_t fill = charging ? COL_OK : (pct < 20 ? COL_WARN : COL_ACCENT);
    g_canvas.fillRect(x + 2, y + 2, fillw, h - 4, fill);
  }
}

// 値を右寄せ無しの簡易行で描画: ラベル(グレー) + 値(色)。size 指定。
static void drawField(int x, int y, const char *label, const char *value,
                      uint16_t valColor, uint8_t labelSize, uint8_t valSize) {
  g_canvas.setTextColor(COL_LABEL, COL_BG);
  g_canvas.setTextSize(labelSize);
  g_canvas.setCursor(x, y);
  g_canvas.print(label);
  g_canvas.setTextColor(valColor, COL_BG);
  g_canvas.setTextSize(valSize);
  g_canvas.print(value);
}

// セクション見出し (アクセント色 + 下線)。
static int drawSection(int x, int y, int w, const char *title) {
  g_canvas.setTextSize(1);
  g_canvas.setTextColor(COL_ACCENT, COL_BG);
  g_canvas.setCursor(x, y);
  g_canvas.print(title);
  g_canvas.drawFastHLine(x, y + 11, w, COL_DIM);
  return y + 16;
}

// 電流を自動レンジ整形 ("%.1f mA" / "%.3f A")。NAN は "---"。
static void fmtCurrent(char *out, size_t n, float a) {
  if (isnan(a)) { snprintf(out, n, "---"); return; }
  if (fabsf(a) < 1.0f) snprintf(out, n, "%.1f mA", a * 1000.0f);
  else                 snprintf(out, n, "%.3f A", a);
}

// 電力を自動レンジ整形 ("%.0f mW" / "%.3f W")。NAN は "---"。
static void fmtPower(char *out, size_t n, float w) {
  if (isnan(w)) { snprintf(out, n, "---"); return; }
  if (w < 1.0f) snprintf(out, n, "%.0f mW", w * 1000.0f);
  else          snprintf(out, n, "%.3f W", w);
}

// 温度整形。NAN は "---"。
static void fmtTemp(char *out, size_t n, float c) {
  if (isnan(c)) snprintf(out, n, "---");
  else          snprintf(out, n, "%.1fC", c);
}

// 下部ページインジケータ (現在ページを塗り円・他は輪郭)。
static void drawPageDots() {
  const int W = g_canvas.width();
  const int H = g_canvas.height();
  const int r = 3, gap = 12;
  int total = PAGE_COUNT * gap;
  int x0 = (W - total) / 2 + gap / 2;
  for (int i = 0; i < PAGE_COUNT; i++) {
    int cx = x0 + i * gap;
    if (i == g_page) g_canvas.fillCircle(cx, H - 6, r, COL_ACCENT);
    else             g_canvas.drawCircle(cx, H - 6, r, COL_DIM);
  }
}

// METER ページ: バッテリ + INA226 + NCIR + エンコーダ (従来ダッシュボード)。
static void drawMeter() {
  const int W = g_canvas.width();
  char val[24];

  g_canvas.fillScreen(COL_BG);

  int x = 6;
  int y = BAR_H + 4;   // 上部タイトルバーの下から開始

  // ---- バッテリー (最上段) --------------------------------------------------
  drawBatteryIcon(x, y, 30, 16, g_r.bat_pct, g_r.bat_chg == 1);
  g_canvas.setTextSize(2);
  if (g_r.bat_pct >= 0) snprintf(val, sizeof(val), "%d%%", g_r.bat_pct);
  else                  snprintf(val, sizeof(val), "--%%");
  g_canvas.setTextColor(g_r.bat_pct >= 0 && g_r.bat_pct < 20 ? COL_WARN : COL_VALUE, COL_BG);
  g_canvas.setCursor(x + 40, y);
  g_canvas.print(val);
  // 充電状態
  g_canvas.setTextSize(1);
  if (g_r.bat_chg == 1) { g_canvas.setTextColor(COL_OK, COL_BG);  g_canvas.setCursor(x + 40, y + 18); g_canvas.print("CHG"); }
  else if (g_r.bat_chg == 0) { g_canvas.setTextColor(COL_LABEL, COL_BG); g_canvas.setCursor(x + 40, y + 18); g_canvas.print("BAT"); }
  // バッテリ電圧 (右側)
  if (!isnan(g_r.bat_v)) {
    snprintf(val, sizeof(val), "%.2fV", g_r.bat_v);
    g_canvas.setTextSize(2);
    g_canvas.setTextColor(COL_LABEL, COL_BG);
    g_canvas.setCursor(W - 6 - (int)strlen(val) * 12, y);
    g_canvas.print(val);
  }
  g_canvas.drawFastHLine(0, y + 30, W, COL_DIM);
  y += 38;

  // ---- INA226 (測定試験のメイン: 大きく表示) --------------------------------
  int ina_hdr_y = y;
  y = drawSection(x, y, W - 12, "INA226  DC METER");
  // ユニット種別トグルチップ (右上)。タップで 1A/10A を切替し NVS 保存。
  {
    const char *un = INA226_UNITS[g_ina_unit].name;
    int cw = (int)strlen(un) * 12 + 16;  // 文字幅(size2=12px) + 左右パディング
    int ch = 20;                         // タップしやすいよう拡大
    int cx = W - 6 - cw;
    int cy = ina_hdr_y - 5;
    g_canvas.fillRoundRect(cx, cy, cw, ch, 4, COL_ACCENT);
    g_canvas.setTextSize(2);
    g_canvas.setTextColor(COL_BG, COL_ACCENT);
    g_canvas.setCursor(cx + 8, cy + 3);
    g_canvas.print(un);
    g_unit_btn_x = cx; g_unit_btn_y = cy; g_unit_btn_w = cw; g_unit_btn_h = ch;
  }
  // V (先頭に "V:" ラベル)
  if (isnan(g_r.ina_v)) snprintf(val, sizeof(val), "---");
  else                  snprintf(val, sizeof(val), "%.3f V", g_r.ina_v);
  g_canvas.setTextSize(3);
  g_canvas.setTextColor(COL_VALUE, COL_BG);
  g_canvas.setCursor(x + 4, y);
  g_canvas.print("V "); g_canvas.print(val);
  y += 30;
  // I (先頭に "I:" ラベル)
  fmtCurrent(val, sizeof(val), g_r.ina_i);
  g_canvas.setTextSize(3);
  g_canvas.setTextColor(COL_ACCENT, COL_BG);
  g_canvas.setCursor(x + 4, y);
  g_canvas.print("I "); g_canvas.print(val);
  y += 30;
  // P (先頭に "P:" ラベル)
  fmtPower(val, sizeof(val), g_r.ina_p);
  g_canvas.setTextSize(3);
  g_canvas.setTextColor(COL_OK, COL_BG);
  g_canvas.setCursor(x + 4, y);
  g_canvas.print("P "); g_canvas.print(val);
  y += 36;

  // ---- NCIR (obj / amb を横並び) --------------------------------------------
  y = drawSection(x, y, W - 12, "NCIR  MLX90614");
  fmtTemp(val, sizeof(val), g_r.t_obj);
  drawField(x + 4, y, "obj ", val, COL_VALUE, 2, 2);
  fmtTemp(val, sizeof(val), g_r.t_amb);
  drawField(W / 2 + 2, y, "amb ", val, COL_LABEL, 2, 2);
  y += 16 + SEC_GAP;   // 1 行 (size2 16px) + セクション余白 → 次セクションへ

  // ---- ENC ------------------------------------------------------------------
  char title[24];
  snprintf(title, sizeof(title), "ENCODER  x%u", g_enc_num);
  y = drawSection(x, y, W - 12, title);
  if (g_enc_num == 0) {
    g_canvas.setTextSize(1);
    g_canvas.setTextColor(COL_LABEL, COL_BG);
    g_canvas.setCursor(x + 4, y);
    g_canvas.print("(no node)");
    y += 14;
  } else {
    // 各エンコーダを 1 行ずつ縦に並べる (名前+累積値、右端に押下ドット)。
    // 表示順は配線 id 順ではなく UID 解決した役割順 = 赤→青で固定 (配線順非依存)。
    uint16_t order[2];
    int on = 0;
    bool used[ENC_MAX + 1] = {false};
    for (size_t k = 0; k < ENC_IDENTITY_N && on < 2; k++) {       // 役割順 (RED, BLUE, ...)
      for (uint16_t id = 1; id <= g_enc_num && id <= 2; id++)
        if (!used[id] && g_enc_ident[id] == (int8_t)k) { order[on++] = id; used[id] = true; }
    }
    for (uint16_t id = 1; id <= g_enc_num && id <= 2 && on < 2; id++)  // 未解決は id 昇順で末尾
      if (!used[id]) { order[on++] = id; used[id] = true; }
    for (int k = 0; k < on; k++) {
      uint16_t id = order[k];
      uint8_t btn = 0;
      chain.getEncoderButtonStatus(id, &btn);
      // UID で解決した役割があれば色・名前を個体固定 (配線順非依存)。
      // 未解決時は従来の位置ベース (id1=赤 / id2=青) にフォールバック。
      int8_t idn = g_enc_ident[id];
      uint16_t encColor = (idn >= 0) ? ENC_IDENTITY[idn].color
                        : (id == 1) ? COL_E1 : COL_E2;
      const char *nm = (idn >= 0) ? ENC_IDENTITY[idn].name : nullptr;
      char line[24];
      if (nm) snprintf(line, sizeof(line), "%-4s %+ld", nm, (long)g_enc_count[id]);
      else    snprintf(line, sizeof(line), "E%u %+ld", id, (long)g_enc_count[id]);
      int dotX = W - 14;   // 行右端に押下ドット
      g_canvas.setTextSize(2);
      g_canvas.setTextColor(encColor, COL_BG);
      g_canvas.setCursor(x + 4, y);
      g_canvas.print(line);
      if (btn) g_canvas.fillCircle(dotX, y + 7, 5, COL_OK);
      else     g_canvas.drawCircle(dotX, y + 7, 5, COL_LABEL);
      y += 18;   // 次のエンコーダ行へ (size2 16px + 余白)
    }
    y += 4;
  }
}

// INFO ページ: NTP 時計 (JST) + 室温 (NCIR amb) + 天気 (気象庁)。
static void drawInfo() {
  const int W = g_canvas.width();
  char buf[40], line[40];

  g_canvas.fillScreen(COL_BG);
  int x = 6, y = BAR_H + 2;   // 上部タイトルバーの下から始める

  // ---- 時計 (NTP 同期時のみ・曜日 日=赤/土=青) ----
  y = drawSection(x, y, W - 12, "CLOCK  (JST)");
  if (g_wifi_state == WIFI_NTP_OK) {
    struct tm t;
    if (getLocalTime(&t, 0)) {
      static const char *wd[] = {"Sun","Mon","Tue","Wed","Thu","Fri","Sat"};
      snprintf(buf, sizeof(buf), "%04d-%02d-%02d ", t.tm_year + 1900, t.tm_mon + 1, t.tm_mday);
      g_canvas.setTextSize(2);
      g_canvas.setTextColor(COL_LABEL, COL_BG);
      g_canvas.setCursor(x + 4, y);
      g_canvas.print(buf);
      uint16_t wcol = (t.tm_wday == 0) ? COL_E1 : (t.tm_wday == 6) ? COL_E2 : COL_LABEL;
      g_canvas.setTextColor(wcol, COL_BG);
      g_canvas.print(wd[t.tm_wday % 7]);
      y += 26;
      snprintf(buf, sizeof(buf), "%02d:%02d:%02d", t.tm_hour, t.tm_min, t.tm_sec);
      g_canvas.setTextSize(4);
      g_canvas.setTextColor(COL_VALUE, COL_BG);
      g_canvas.setCursor(x + 4, y);
      g_canvas.print(buf);
      y += 42;
    }
  } else {
    g_canvas.setTextSize(2);
    g_canvas.setTextColor(COL_LABEL, COL_BG);
    g_canvas.setCursor(x + 4, y);
    g_canvas.print(g_wifi_state == WIFI_CONNECTED_NO_NTP ? "NTP sync..." :
                   g_wifi_configured ? "no time yet" : "no wifi cfg");
    y += 28;
  }

  // ---- 室温 (NCIR amb) ----
  // CLOCK セクションの最終行 → 次の WEATHER 見出しまでを METER と同じ余白に揃える。
  if (!isnan(g_r.t_amb)) {
    snprintf(buf, sizeof(buf), "%.1fC", g_r.t_amb);
    drawField(x + 4, y, "room ", buf, COL_ACCENT, 2, 2);
    y += 16 + SEC_GAP;   // size2 テキスト(16px) + セクション余白
  }

  // ---- 天気 (気象庁) ----
  snprintf(buf, sizeof(buf), "WEATHER  %s", WX_PLACE);
  y = drawSection(x, y, W - 12, buf);
  if (g_wx_ok) {
    // 今日 (カテゴリ + 直近気温)
    if (g_wx_now_temp != INT_MIN) snprintf(line, sizeof(line), "%s %dC", g_wx_today.cat, g_wx_now_temp);
    else                         snprintf(line, sizeof(line), "%s", g_wx_today.cat);
    drawField(x + 4, y, "now ", line, COL_VALUE, 2, 2); y += 22;
    if (g_wx_today.pop >= 0) {
      snprintf(line, sizeof(line), "%d%%", g_wx_today.pop);
      drawField(x + 4, y, "pop ", line, COL_LABEL, 2, 2); y += 22;
    }
    // 明日 (カテゴリ + 最高/最低)
    if (g_wx_tom.tmax != INT_MIN || g_wx_tom.tmin != INT_MIN) {
      char hi[8] = "--", lo[8] = "--";
      if (g_wx_tom.tmax != INT_MIN) snprintf(hi, sizeof(hi), "%d", g_wx_tom.tmax);
      if (g_wx_tom.tmin != INT_MIN) snprintf(lo, sizeof(lo), "%d", g_wx_tom.tmin);
      snprintf(line, sizeof(line), "%s %s/%s", g_wx_tom.cat, hi, lo);
    } else {
      snprintf(line, sizeof(line), "%s", g_wx_tom.cat);
    }
    drawField(x + 4, y, "tom ", line, COL_VALUE, 2, 2); y += 22;
    // 取得時刻
    snprintf(line, sizeof(line), "upd %s", g_wx_upd);
    g_canvas.setTextSize(1);
    g_canvas.setTextColor(COL_DIM, COL_BG);
    g_canvas.setCursor(x + 4, y);
    g_canvas.print(line); y += 14;
  } else {
    g_canvas.setTextSize(1);
    g_canvas.setTextColor(COL_LABEL, COL_BG);
    g_canvas.setCursor(x + 4, y);
    g_canvas.print(g_wifi_state >= WIFI_CONNECTED_NO_NTP ? "fetching..." : "(needs wifi)");
    y += 14;
  }
}

// SYS ページ: ネットワーク詳細 + システム情報。
static void drawSys() {
  const int W = g_canvas.width();
  char buf[48];

  g_canvas.fillScreen(COL_BG);
  int x = 6, y = BAR_H + 2;   // 上部タイトルバーの下から始める

  // ---- ネットワーク ----
  y = drawSection(x, y, W - 12, "NETWORK");
  const char *st =
      !g_wifi_configured                ? "not configured" :
      g_wifi_state == WIFI_CONNECTING ? "connecting..." :
      (g_wifi_state >= WIFI_CONNECTED_NO_NTP) ? "connected" : "down";
  uint16_t stcol = (g_wifi_state >= WIFI_CONNECTED_NO_NTP) ? COL_OK :
                   g_wifi_configured ? COL_WARN : COL_LABEL;
  // 項目名は最長ラベル+2 で左詰めし、値との間に半角 2 空き以上を確保して揃える。
  drawField(x + 4, y, "stat ", st, stcol, 2, 2); y += 24;
  if (g_wifi_state >= WIFI_CONNECTED_NO_NTP) {
    snprintf(buf, sizeof(buf), "%.18s", WiFi.SSID().c_str());
    drawField(x + 4, y, "ssid   ", buf, COL_VALUE, 1, 2); y += 20;
    snprintf(buf, sizeof(buf), "%d dBm", WiFi.RSSI());
    drawField(x + 4, y, "rssi   ", buf, COL_VALUE, 1, 2); y += 20;
    snprintf(buf, sizeof(buf), "%s", WiFi.localIP().toString().c_str());
    drawField(x + 4, y, "ip     ", buf, COL_VALUE, 1, 2); y += 20;
    snprintf(buf, sizeof(buf), "%s", WiFi.gatewayIP().toString().c_str());
    drawField(x + 4, y, "gw     ", buf, COL_LABEL, 1, 2); y += 20;
  }
  snprintf(buf, sizeof(buf), "%s", WiFi.macAddress().c_str());
  // NETWORK セクションの最終行 → 次の SYSTEM 見出しまでを METER と同じ余白に揃える。
  drawField(x + 4, y, "mac    ", buf, COL_LABEL, 1, 1); y += 8 + SEC_GAP;  // size1(8px)+余白

  // ---- システム ----
  y = drawSection(x, y, W - 12, "SYSTEM");
  uint32_t s = millis() / 1000;
  snprintf(buf, sizeof(buf), "%02u:%02u:%02u", (unsigned)(s / 3600), (unsigned)((s / 60) % 60), (unsigned)(s % 60));
  drawField(x + 4, y, "up     ", buf, COL_VALUE, 1, 2); y += 20;
  // heap/psram は「空き / 合計」で表示 (getFreeHeap=現在の空き・getHeapSize=合計)。
  snprintf(buf, sizeof(buf), "%u/%u KB",
           (unsigned)(ESP.getFreeHeap() / 1024), (unsigned)(ESP.getHeapSize() / 1024));
  drawField(x + 4, y, "heap   ", buf, COL_VALUE, 1, 2); y += 20;
  snprintf(buf, sizeof(buf), "%.1f/%.1f MB",
           ESP.getFreePsram() / 1048576.0, ESP.getPsramSize() / 1048576.0);
  drawField(x + 4, y, "psram  ", buf, COL_VALUE, 1, 2); y += 20;
  drawField(x + 4, y, "fw     ", FW_VERSION, COL_ACCENT, 1, 2); y += 20;
}

// ---------------------------------------------------------------------------
// IMU 水準器・下げ振り (内蔵 BMI270)
// ---------------------------------------------------------------------------

// 加速度を読み、平滑化して FLAT(g_angX/g_angY/g_tilt) と EDGE(g_edgeA/g_edgeB) を更新。
static void updateAngles() {
  float ax, ay, az;
  if (!M5.Imu.getAccel(&ax, &ay, &az)) return;  // 新データ無しなら前回値を維持
  ax *= ACC_SIGN_X; ay *= ACC_SIGN_Y; az *= ACC_SIGN_Z;
  g_fax += ACCEL_ALPHA * (ax - g_fax);
  g_fay += ACCEL_ALPHA * (ay - g_fay);
  g_faz += ACCEL_ALPHA * (az - g_faz);

  // FLAT: 底面 (Z 軸) を下とみなす 2 軸の傾き。
  float rawX = atan2f(g_fax, g_faz) * R2D;
  float rawY = atan2f(g_fay, g_faz) * R2D;
  g_angX = rawX - (g_relative ? g_offX : 0.0f);
  g_angY = rawY - (g_relative ? g_offY : 0.0f);
  float mag = sqrtf(g_fax * g_fax + g_fay * g_fay + g_faz * g_faz);
  if (mag > 0.01f) g_tilt = acosf(fabsf(g_faz) / mag) * R2D;

  // EDGE: 手前側面 (前後 Y 軸 |ay|) を下とみなす 2 軸の傾き。
  float vdown = fabsf(g_fay);
  float rawA = atan2f(EDGE_SIGN_A * g_fax, vdown) * R2D;
  float rawB = atan2f(EDGE_SIGN_B * g_faz, vdown) * R2D;
  g_edgeA = rawA - (g_relative ? g_offA : 0.0f);
  g_edgeB = rawB - (g_relative ? g_offB : 0.0f);
}

// 現在の生角度をゼロ点として控える (相対測定の基準)。
static void captureZero() {
  g_offX = atan2f(g_fax, g_faz) * R2D;
  g_offY = atan2f(g_fay, g_faz) * R2D;
  float vdown = fabsf(g_fay);
  g_offA = atan2f(EDGE_SIGN_A * g_fax, vdown) * R2D;
  g_offB = atan2f(EDGE_SIGN_B * g_faz, vdown) * R2D;
}

// 相対測定中インジケータ (右上の "REL")。
static void drawRelFlag() {
  if (!g_relative) return;
  g_canvas.setTextSize(1);
  g_canvas.setTextColor(COL_WARN, COL_BG);
  g_canvas.setCursor(g_canvas.width() - 22, BAR_H + 4);   // 上部バーの下(右)
  g_canvas.print("REL");
}

// LEVEL ページ: 底面を水平面とする円形気泡水準器 (縦 240×320 用レイアウト)。
static void drawLevel() {
  const int W = g_canvas.width();
  g_canvas.fillScreen(COL_BG);
  // タイトルは上部バーが "LEVEL" を表示するため、ここでは描かない。

  const int cx = W / 2;
  const int cy = 150;
  const int R  = W / 2 - 14;
  bool level = (fabsf(g_angX) <= LEVEL_TOL_DEG && fabsf(g_angY) <= LEVEL_TOL_DEG);
  uint16_t ring = level ? COL_OK : COL_DIM;

  g_canvas.drawCircle(cx, cy, R, ring);
  g_canvas.drawCircle(cx, cy, R / 2, COL_DIM);
  int tolR = (int)(LEVEL_TOL_DEG / BUBBLE_FS_DEG * (R - 18));
  if (tolR < 10) tolR = 10;
  g_canvas.drawCircle(cx, cy, tolR, COL_ACCENT);
  g_canvas.drawFastHLine(cx - R, cy, 2 * R, ring);
  g_canvas.drawFastVLine(cx, cy - R, 2 * R, ring);

  // 表示は rotation=0 (既定の横向きから左 90° 回転)。IMU 軸は本体固定なので canvas の
  // 水平/垂直へ入れ替える。気泡は「高い側」へ動く = 重力方向 (PLUMB の向き) の逆のため、
  // PLUMB の射影 (gx=g_fay / gy=-g_fax) に対し符号を反転した割当にする。
  //   画面水平 ← -本体Y(g_angY) / 画面垂直 ← +本体X(g_angX)。
  float pH = -g_angY;   // 画面水平方向の傾き [deg]
  float pV =  g_angX;   // 画面垂直方向の傾き [deg]
  float nx = pH / BUBBLE_FS_DEG; if (nx > 1) nx = 1; if (nx < -1) nx = -1;
  float ny = pV / BUBBLE_FS_DEG; if (ny > 1) ny = 1; if (ny < -1) ny = -1;
  const int bR = 18;
  int bx = cx + (int)(nx * (R - bR));
  int by = cy + (int)(ny * (R - bR));
  g_canvas.fillCircle(bx, by, bR, level ? COL_OK : COL_ACCENT);
  g_canvas.drawCircle(bx, by, bR, COL_VALUE);

  // 数値は画面軸に合わせて表示 (X=画面水平 / Y=画面垂直)。
  char buf[16];
  int ty = cy + R + 14;
  g_canvas.setTextSize(2);
  g_canvas.setTextColor(COL_LABEL, COL_BG); g_canvas.setCursor(18, ty); g_canvas.print("X");
  g_canvas.setTextColor(COL_VALUE, COL_BG); snprintf(buf, sizeof(buf), "%+.1f", pH);
  g_canvas.setCursor(38, ty); g_canvas.print(buf);
  g_canvas.setTextColor(COL_LABEL, COL_BG); g_canvas.setCursor(W / 2 + 8, ty); g_canvas.print("Y");
  g_canvas.setTextColor(COL_VALUE, COL_BG); snprintf(buf, sizeof(buf), "%+.1f", pV);
  g_canvas.setCursor(W / 2 + 28, ty); g_canvas.print(buf);
  if (level) {
    g_canvas.setTextColor(COL_OK, COL_BG);
    g_canvas.setCursor(cx - 30, ty + 24); g_canvas.print("LEVEL");
  }
  drawRelFlag();
}

// PLUMB ページ: 手前側面を下とする縦置きの「下げ振り分銅」(縦 240×320 用)。
static void drawPlumb() {
  const int W = g_canvas.width();
  const int H = g_canvas.height();
  g_canvas.fillScreen(COL_BG);

  const int cx = W / 2;
  const int topY = 60;                             // 固定点 (糸の支点) の y
  g_canvas.drawFastHLine(0, topY, W, COL_VALUE);   // 上部水平線 (白 1px・y=60)
  g_canvas.drawFastVLine(cx, 0, H, COL_VALUE);     // 左右中央の垂直線 (白 1px)

  // 重力を canvas 平面へ射影し、その方向 (=真の鉛直) へ糸を垂らす (rotation=0 対応)。
  // 画面水平成分 ← 本体Y(g_fay) / 画面垂直成分(下+) ← -本体X(g_fax)。
  // ⚠️ 縦持ちで分銅が下へ垂れず横/上へ向く場合は gx/gy の符号を調整する。
  const int L = 110;                  // 糸長 (< cx=120 で端に触れず自由円弧)
  float gx = g_fay;                   // 画面水平方向の重力成分 [G]
  float gy = -g_fax;                  // 画面垂直方向の重力成分 [G]
  int bx = cx + (int)(L * gx);
  int by = topY + (int)(L * gy);
  if (by < topY) by = topY;           // 上下逆さ時に固定点より上へ出ないよう抑える
  if (bx < 6) bx = 6; if (bx > W - 6) bx = W - 6;
  g_canvas.drawLine(cx, topY, bx, by, COL_E1);     // 糸 (赤 1px)
  g_canvas.fillCircle(bx, by, 6, COL_E1);          // 分銅 (直径 約12px)

  float ang = atan2f(gx, gy) * R2D;   // 鉛直からの左右ズレ角
  char buf[24];
  snprintf(buf, sizeof(buf), "PLUMB %+.1f", ang);
  g_canvas.setTextSize(2);
  g_canvas.setTextColor(fabsf(ang) <= LEVEL_TOL_DEG ? COL_OK : COL_ACCENT, COL_BG);
  g_canvas.setCursor(4, H - 28);
  g_canvas.print(buf);
}

// 残り時間の右上に小さくバッテリー残量を描く (TIMER ページ用)。
static void drawTimerBattery() {
  int pct = M5.Power.getBatteryLevel();
  bool chg = M5.Power.isCharging() == 1;
  char buf[8];
  if (pct >= 0) snprintf(buf, sizeof(buf), "%d%%", pct);
  else          snprintf(buf, sizeof(buf), "--%%");
  uint16_t col = chg ? COL_OK : (pct >= 0 && pct < 20 ? COL_WARN : COL_LABEL);
  g_canvas.setTextDatum(textdatum_t::top_right);
  g_canvas.setTextColor(col, COL_BG);
  g_canvas.setTextSize(1);
  g_canvas.drawString(buf, g_canvas.width() - 4, BAR_H + 4);   // 上部バーの下(右)
  g_canvas.setTextDatum(textdatum_t::top_left);  // 既定に戻す
}

// ---- 誤操作防止ダイアログ (MENU / CONFIRM) のボタン配置 (縦積み・全幅) -------
// 公演中に指が触れてもタイマーが途切れないよう、RUNNING は下スワイプで MENU、
// DONE は下スワイプで CONFIRM を挟む。いずれもボタンのタップで初めて確定する。
static constexpr int TDLG_X = 20;   // ボタン左端
static constexpr int TDLG_W = 200;  // ボタン幅 (240 - 左右 20)
static constexpr int TDLG_H = 46;   // ボタン高
// 実行中メニュー: PAUSE / BACK / END の 3 ボタン。
static constexpr int TMENU_PAUSE_Y = 120;
static constexpr int TMENU_BACK_Y  = 178;
static constexpr int TMENU_END_Y   = 236;
// 終了確認: BACK / END の 2 ボタン。
static constexpr int TCONF_BACK_Y  = 150;
static constexpr int TCONF_END_Y   = 208;

// 点 (x,y) が全幅ボタン (上端 by) の矩形内かを判定する。
static bool tmInBtn(int x, int y, int by) {
  return x >= TDLG_X && x < TDLG_X + TDLG_W && y >= by && y < by + TDLG_H;
}

// 全幅ボタンを枠線 + 中央ラベルで描く。
static void tmDrawBtn(int by, const char *label, uint16_t col) {
  g_canvas.drawRoundRect(TDLG_X, by, TDLG_W, TDLG_H, 8, col);
  g_canvas.setTextDatum(textdatum_t::middle_center);
  g_canvas.setTextColor(col, COL_BG);
  g_canvas.setTextSize(3);
  g_canvas.drawString(label, TDLG_X + TDLG_W / 2, by + TDLG_H / 2);
}

// ダイアログ共通ヘッダ (タイトル + 現在の残り/超過時間)。
static void tmDialogHeader(const char *title) {
  const int cx = g_canvas.width() / 2;
  g_canvas.setTextDatum(textdatum_t::top_center);
  g_canvas.setTextColor(COL_VALUE, COL_BG);
  g_canvas.setTextSize(3);
  g_canvas.drawString(title, cx, BAR_H + 16);

  long remMs = tmRemainingMs();
  bool over  = (remMs < 0);
  long secs  = (over ? -remMs : remMs) / 1000;
  char buf[16], sub[24];
  tmFmt(secs, buf, sizeof(buf));
  snprintf(sub, sizeof(sub), over ? "overrun +%s" : "left %s", buf);
  g_canvas.setTextColor(COL_LABEL, COL_BG);
  g_canvas.setTextSize(2);
  g_canvas.drawString(sub, cx, BAR_H + 52);
}

// TIMER ページ: プリセット選択 (SETUP) / カウントダウン (RUNNING/PAUSED/DONE)。
// 縦向き 240×320。ドーナツを中央に置き、内側に残り/経過時刻を重ねる。
static void drawTimer() {
  const int W = g_canvas.width();    // 240
  const int H = g_canvas.height();   // 320
  g_canvas.fillScreen(COL_BG);

  const int cx = W / 2;
  bool blink = ((millis() / 500) & 1) != 0;   // 0.5s 周期の点滅位相
  char buf[16], line[24];

  // ---- SETUP: プリセット選択 ----
  if (g_tm_state == TM_SETUP) {
    g_canvas.setTextDatum(textdatum_t::top_center);
    g_canvas.setTextColor(COL_ACCENT, COL_BG);
    g_canvas.setTextSize(2);
    g_canvas.drawString("SET TIME", cx, BAR_H + 2);

    snprintf(buf, sizeof(buf), "%d", PRESET_MIN[g_tm_preset]);
    g_canvas.setTextDatum(textdatum_t::middle_center);
    g_canvas.setTextColor(COL_VALUE, COL_BG);
    g_canvas.setTextSize(8);
    g_canvas.drawString(buf, cx, H / 2 - 10);
    g_canvas.setTextColor(COL_LABEL, COL_BG);
    g_canvas.setTextSize(2);
    g_canvas.drawString("MIN", cx, H / 2 + 48);

    // 上下送りインジケータ。
    g_canvas.setTextColor(g_tm_preset < PRESET_COUNT - 1 ? COL_ACCENT : COL_DIM, COL_BG);
    g_canvas.setTextSize(3);
    g_canvas.drawString("^", cx, 70);
    g_canvas.setTextColor(g_tm_preset > 0 ? COL_ACCENT : COL_DIM, COL_BG);
    g_canvas.drawString("v", cx, H - 78);

    // プリセット位置ドット。
    const int gap = 16;
    int x0 = (W - PRESET_COUNT * gap) / 2 + gap / 2;
    for (int i = 0; i < PRESET_COUNT; i++) {
      int px = x0 + i * gap;
      if (i == g_tm_preset) g_canvas.fillCircle(px, H - 44, 3, COL_ACCENT);
      else                  g_canvas.drawCircle(px, H - 44, 3, COL_DIM);
    }

    g_canvas.setTextDatum(textdatum_t::bottom_center);
    g_canvas.setTextColor(COL_LABEL, COL_BG);
    g_canvas.setTextSize(1);
    g_canvas.drawString("swipe up/down  /  tap: start", cx, H - 24);
    drawTimerBattery();
    return;
  }

  // ---- MENU: 実行中メニュー (PAUSE / BACK / END) ----
  if (g_tm_state == TM_MENU) {
    tmDialogHeader("TIMER MENU");
    tmDrawBtn(TMENU_PAUSE_Y, "PAUSE", COL_WARN);
    tmDrawBtn(TMENU_BACK_Y,  "BACK",  COL_ACCENT);
    tmDrawBtn(TMENU_END_Y,   "END",   COL_RED);
    g_canvas.setTextDatum(textdatum_t::bottom_center);
    g_canvas.setTextColor(COL_LABEL, COL_BG);
    g_canvas.setTextSize(1);
    g_canvas.drawString("tap a button  /  swipe: back", cx, H - 24);
    drawTimerBattery();
    return;
  }

  // ---- CONFIRM: 終了確認 (BACK / END) ----
  if (g_tm_state == TM_CONFIRM) {
    tmDialogHeader("END TIMER?");
    tmDrawBtn(TCONF_BACK_Y, "BACK", COL_ACCENT);
    tmDrawBtn(TCONF_END_Y,  "END",  COL_RED);
    g_canvas.setTextDatum(textdatum_t::bottom_center);
    g_canvas.setTextColor(COL_LABEL, COL_BG);
    g_canvas.setTextSize(1);
    g_canvas.drawString("tap a button  /  swipe: back", cx, H - 24);
    drawTimerBattery();
    return;
  }

  // ---- RUNNING / PAUSED / DONE: ドーナツ + 時刻 ----
  const int cy   = H / 2 - 6;
  const int rOut = 108;
  const int rIn  = 82;

  long remMs = tmRemainingMs();
  bool over  = (remMs < 0);
  float frac = (g_tm_total_ms > 0) ? (float)remMs / (float)g_tm_total_ms : 0.0f;
  if (frac < 0) frac = 0; if (frac > 1) frac = 1;

  // 残り割合 → 色。
  uint16_t arcCol = (frac <= 0.10f) ? COL_RED : (frac <= 0.25f) ? COL_WARN : COL_OK;
  bool urgent = (g_tm_state == TM_RUNNING && remMs > 0 && remMs <= 10000);  // 残り10秒
  bool hideArc = over || (urgent && blink);

  // 経過部の溝 (全周) → 残り弧 (12時=270°から時計回り)。
  g_canvas.fillArc(cx, cy, rIn, rOut, 0, 360, COL_TRACK);
  if (frac > 0.0f && !hideArc) {
    float sweep = frac * 360.0f; if (sweep > 359.9f) sweep = 359.9f;
    g_canvas.fillArc(cx, cy, rIn, rOut, 270.0f, 270.0f + sweep, arcCol);
  }

  // 上部ステータス行 (バーの下)。
  const int stY = BAR_H + 2;
  g_canvas.setTextDatum(textdatum_t::top_center);
  g_canvas.setTextSize(2);
  if (g_tm_state == TM_DONE) {
    g_canvas.setTextColor(blink ? COL_RED : COL_LABEL, COL_BG);
    g_canvas.drawString("TIME UP", cx, stY);
  } else if (g_tm_state == TM_PAUSED) {
    snprintf(line, sizeof(line), "%d MIN  PAUSED", PRESET_MIN[g_tm_preset]);
    g_canvas.setTextColor(blink ? COL_WARN : COL_LABEL, COL_BG);
    g_canvas.drawString(line, cx, stY);
  } else {
    snprintf(line, sizeof(line), "%d MIN", PRESET_MIN[g_tm_preset]);
    g_canvas.setTextColor(COL_ACCENT, COL_BG);
    g_canvas.drawString(line, cx, stY);
  }

  // 中央: 残り時間 (超過時は +MM:SS を赤)。桁数に応じてサイズを落とす (内径に収める)。
  long remSec = (over ? -remMs : remMs) / 1000;
  tmFmt(remSec, buf, sizeof(buf));
  g_canvas.setTextDatum(textdatum_t::middle_center);
  if (over) {
    snprintf(line, sizeof(line), "+%s", buf);
    g_canvas.setTextColor(COL_RED, COL_BG);
    g_canvas.setTextSize(strlen(line) > 6 ? 3 : 4);
    g_canvas.drawString(line, cx, cy - 8);
  } else {
    g_canvas.setTextColor(COL_VALUE, COL_BG);
    g_canvas.setTextSize(strlen(buf) > 5 ? 3 : 4);  // H:MM:SS は size3
    g_canvas.drawString(buf, cx, cy - 8);
  }

  // 中央下: 経過時間 (小)。
  long elSec = tmElapsedMs() / 1000;
  tmFmt(elSec, buf, sizeof(buf));
  snprintf(line, sizeof(line), "elapsed %s", buf);
  g_canvas.setTextColor(COL_LABEL, COL_BG);
  g_canvas.setTextSize(1);
  g_canvas.drawString(line, cx, cy + 26);

  // 操作ヒント。
  g_canvas.setTextDatum(textdatum_t::bottom_center);
  g_canvas.setTextColor(COL_LABEL, COL_BG);
  g_canvas.setTextSize(1);
  const char *hint = (g_tm_state == TM_DONE)   ? "swipe: end"
                   : (g_tm_state == TM_PAUSED) ? "tap: resume / swipe: reset"
                                               : "swipe: menu";
  g_canvas.drawString(hint, cx, H - 24);
  drawTimerBattery();
}

// 上部タイトルバー (全ページ共通・最前面)。左に ≡、続けて現在ページ名。全幅がタップ標的。
static void drawTopBar() {
  const int W = g_canvas.width();
  g_canvas.fillRect(0, 0, W, BAR_H, COL_BG);
  for (int i = 0; i < 3; i++)               // ≡ アイコン
    g_canvas.drawFastHLine(6, 7 + i * 5, 14, COL_ACCENT);
  g_canvas.setTextDatum(textdatum_t::middle_left);
  g_canvas.setTextColor(COL_ACCENT, COL_BG);
  g_canvas.setTextSize(2);
  g_canvas.drawString(PAGE_NAME[g_page], 28, BAR_H / 2);
  g_canvas.drawFastHLine(0, BAR_H - 1, W, COL_DIM);
  g_canvas.setTextDatum(textdatum_t::top_left);   // 既定に戻す
}

// ページメニュー (縦リストのオーバーレイ)。現在ページに •、カーソル行を反転表示。
static void drawMenu() {
  const int W = g_canvas.width();
  const int H = g_canvas.height();
  g_canvas.fillScreen(COL_BG);
  g_canvas.setTextDatum(textdatum_t::top_center);
  g_canvas.setTextColor(COL_ACCENT, COL_BG);
  g_canvas.setTextSize(2);
  g_canvas.drawString("PAGES", W / 2, 8);

  const int top = 34, rowH = (H - top - 26) / PAGE_COUNT;
  for (int i = 0; i < PAGE_COUNT; i++) {
    int y = top + i * rowH;
    bool cur = (i == g_menu_cursor);
    if (cur) g_canvas.fillRoundRect(8, y, W - 16, rowH - 4, 4, COL_ACCENT);
    g_canvas.setTextDatum(textdatum_t::middle_left);
    g_canvas.setTextColor(cur ? COL_BG : COL_VALUE, cur ? COL_ACCENT : COL_BG);
    g_canvas.setTextSize(2);
    g_canvas.drawString(PAGE_NAME[i], 20, y + (rowH - 4) / 2);
    if (i == g_page) {   // 現在表示中のページに印
      g_canvas.setTextColor(cur ? COL_BG : COL_OK, cur ? COL_ACCENT : COL_BG);
      g_canvas.setTextDatum(textdatum_t::middle_right);
      g_canvas.drawString("<", W - 20, y + (rowH - 4) / 2);
    }
  }
  g_canvas.setTextDatum(textdatum_t::bottom_center);
  g_canvas.setTextColor(COL_LABEL, COL_BG);
  g_canvas.setTextSize(1);
  g_canvas.drawString(g_enc_num > 0 ? "tap row / knob: turn+press" : "tap a page  (menu to close)",
                      W / 2, H - 6);
}

// 現在ページを描画 → (メニュー時はオーバーレイ) → 一括転送。
static void drawCurrentPage() {
  if (g_menu_open) {
    drawMenu();
    g_canvas.pushSprite(0, 0);
    return;
  }
  switch (g_page) {
    case PAGE_INFO:  drawInfo();  break;
    case PAGE_SYS:   drawSys();   break;
    case PAGE_LEVEL: drawLevel(); break;
    case PAGE_PLUMB: drawPlumb(); break;
    case PAGE_TIMER: drawTimer(); break;
    case PAGE_METER:
    default:         drawMeter(); break;
  }
  drawPageDots();
  drawTopBar();
  g_canvas.pushSprite(0, 0);
}

// ---------------------------------------------------------------------------
// タッチ: 左右スワイプでページ送り。
// ---------------------------------------------------------------------------
static void handleTouch() {
  if (M5.Touch.getCount() == 0) return;
  auto d = M5.Touch.getDetail();
  // フリック確定 or 指離し時に、始点からの移動量で判定。
  if (d.wasFlicked() || d.wasReleased()) {
    int dx = d.distanceX();
    int dy = d.distanceY();
    bool tap = (abs(dx) < 16 && abs(dy) < 16);

    // --- メニュー表示中: 行タップで選択ジャンプ / 上部バーのタップで閉じる ---
    if (g_menu_open) {
      if (tap) {
        if (d.y < BAR_H) {
          g_menu_open = false;                       // 上部バー再タップで閉じる
        } else {
          const int H = g_canvas.height();
          const int top = 34, rowH = (H - top - 26) / PAGE_COUNT;
          int i = (d.y - top) / rowH;
          if (d.y >= top && i >= 0 && i < PAGE_COUNT) { g_page = i; g_menu_open = false; }
        }
        g_redraw = true;
      }
      return;   // メニュー中は他のジェスチャを無視
    }

    // --- メニュー閉時: 上部バー(全幅×BAR_H)のタップでメニューを開く ---
    if (tap && d.y < BAR_H) {
      g_menu_open = true; g_menu_cursor = g_page; g_redraw = true;
      return;
    }

    if (dx <= -SWIPE_THRESHOLD && abs(dx) > abs(dy)) {        // 左へスワイプ → 次ページ
      g_page = (g_page + 1) % PAGE_COUNT;
      g_redraw = true;
    } else if (dx >= SWIPE_THRESHOLD && abs(dx) > abs(dy)) {  // 右へスワイプ → 前ページ
      g_page = (g_page + PAGE_COUNT - 1) % PAGE_COUNT;
      g_redraw = true;
    } else if (g_page == PAGE_TIMER) {
      // TIMER ページ: 左右はページ送り(上で処理済)、上下スワイプ=プリセット/リセット、タップ=開始/停止。
      bool tap    = (abs(dx) < 16 && abs(dy) < 16);
      bool vSwipe = (abs(dy) >= SWIPE_THRESHOLD && abs(dy) > abs(dx));
      switch (g_tm_state) {
        case TM_SETUP:
          if (vSwipe) {
            if (dy < 0 && g_tm_preset < PRESET_COUNT - 1) g_tm_preset++;  // 上=長く
            else if (dy > 0 && g_tm_preset > 0)           g_tm_preset--;  // 下=短く
            tmSavePreset(); g_redraw = true;
          } else if (tap) { tmStart(); g_redraw = true; }
          break;
        case TM_RUNNING:
          // 公演中の誤タッチ対策: タップ無効。スワイプでメニューを開く。
          if (vSwipe) { g_tm_state = TM_MENU; g_redraw = true; }
          break;
        case TM_PAUSED:
          if (vSwipe)     { tmReset();  g_redraw = true; }
          else if (tap)   { tmResume(); g_redraw = true; }
          break;
        case TM_DONE:
          // タップでは戻らない。スワイプで終了確認へ進む。
          if (vSwipe) { g_tm_state = TM_CONFIRM; g_redraw = true; }
          break;
        case TM_MENU:
          // ボタンをタップして確定。領域外タップは無視 (誤操作防止)。
          if (tap) {
            if (tmInBtn(d.x, d.y, TMENU_END_Y))        { tmReset();  g_redraw = true; }  // END → SETUP へ
            else if (tmInBtn(d.x, d.y, TMENU_PAUSE_Y)) { tmPause();  g_redraw = true; }  // PAUSE → 一時停止
            else if (tmInBtn(d.x, d.y, TMENU_BACK_Y))  { g_tm_state = TM_RUNNING; g_redraw = true; }  // BACK → 実行へ
          } else if (vSwipe) { g_tm_state = TM_RUNNING; g_redraw = true; }  // スワイプで閉じる
          break;
        case TM_CONFIRM:
          if (tap) {
            if (tmInBtn(d.x, d.y, TCONF_END_Y))       { tmReset(); g_redraw = true; }  // END → SETUP へ
            else if (tmInBtn(d.x, d.y, TCONF_BACK_Y)) { g_tm_state = TM_DONE; g_redraw = true; }  // BACK → DONE へ
          } else if (vSwipe) { g_tm_state = TM_DONE; g_redraw = true; }  // スワイプで取消
          break;
      }
    } else if (abs(dx) < 16 && abs(dy) < 16 && g_page == PAGE_LEVEL) {
      // タップ: 水準器ページのみゼロ点をトグル (相対測定)。下げ振りは絶対鉛直のため対象外。
      if (g_relative) g_relative = false;
      else { captureZero(); g_relative = true; }
      g_redraw = true;
    } else if (abs(dx) < 16 && abs(dy) < 16 && g_page == PAGE_METER) {
      // タップ: INA226 ユニット種別チップ (右上) を押したら 1A/10A をトグルし NVS 保存。
      const int pad = 16;   // チップ周囲に余裕を持たせ押しやすくする
      if (d.x >= g_unit_btn_x - pad && d.x <= g_unit_btn_x + g_unit_btn_w + pad &&
          d.y >= g_unit_btn_y - pad && d.y <= g_unit_btn_y + g_unit_btn_h + pad) {
        g_ina_unit = (g_ina_unit + 1) % INA226_UNIT_COUNT;
        g_prefs.putInt("ina_unit", g_ina_unit);
        // シャント値が異なるため CAL レジスタも書き直す (LSB だけの切替では不足)。
        writeWord16(INA226_ADDR, INA_REG_CAL, INA226_UNITS[g_ina_unit].cal);
        Serial.printf("{\"log\":\"ina226_unit\",\"unit\":\"%s\",\"cal\":%u}\n",
                      INA226_UNITS[g_ina_unit].name, INA226_UNITS[g_ina_unit].cal);
        g_redraw = true;
      }
    }
  }
}

// ---------------------------------------------------------------------------
// Wi-Fi / NTP の状態遷移 (非ブロッキング)。loop から毎回呼ぶ。
// ---------------------------------------------------------------------------
// ---------------------------------------------------------------------------
// 天気: 気象庁 forecast JSON を取得・パース (INFO 画面)。
// ---------------------------------------------------------------------------

// 天気コード先頭桁 → カテゴリ (1=晴/2=曇/3=雨/4=雪)。日本語フォント不要。
static const char *wxCat(const char *code) {
  if (!code || !code[0]) return "-";
  switch (code[0]) {
    case '1': return "Sunny";
    case '2': return "Cloudy";
    case '3': return "Rain";
    case '4': return "Snow";
    default:  return "-";
  }
}

// 気象庁 forecast JSON を取得して g_wx_* を更新。NTP 同期後に呼ぶ (日付計算に必要)。
static void fetchWeather() {
  WiFiClientSecure client;
  client.setInsecure();   // 証明書検証スキップ (公開天気データの表示用途)
  HTTPClient http;
  http.setTimeout(8000);
  const char *url = "https://www.jma.go.jp/bosai/forecast/data/forecast/" WX_AREA ".json";
  if (!http.begin(client, url)) {
    Serial.println("{\"log\":\"wx\",\"ok\":0,\"err\":\"begin\"}");
    return;
  }
  int code = http.GET();
  if (code != 200) {
    Serial.printf("{\"log\":\"wx\",\"ok\":0,\"http\":%d}\n", code);
    http.end();
    return;
  }

  static PsramAllocator psramAlloc;
  JsonDocument doc(&psramAlloc);
  DeserializationError err = deserializeJson(doc, http.getStream());
  http.end();
  if (err) {
    Serial.printf("{\"log\":\"wx\",\"ok\":0,\"json\":\"%s\"}\n", err.c_str());
    return;
  }

  JsonArray root = doc.as<JsonArray>();
  if (root.isNull() || root.size() < 1) {
    Serial.println("{\"log\":\"wx\",\"ok\":0,\"err\":\"shape\"}");
    return;
  }
  JsonArray ts = root[0]["timeSeries"].as<JsonArray>();
  if (ts.isNull() || ts.size() < 3) {
    Serial.println("{\"log\":\"wx\",\"ok\":0,\"err\":\"ts\"}");
    return;
  }

  // ---- 今日/明日の日付文字列 (NTP 時刻から) ----
  char todayStr[11] = "", tomStr[11] = "";
  struct tm t;
  if (getLocalTime(&t, 0)) {
    strftime(todayStr, sizeof(todayStr), "%Y-%m-%d", &t);
    time_t tt = mktime(&t) + 86400;
    struct tm t2;
    localtime_r(&tt, &t2);
    strftime(tomStr, sizeof(tomStr), "%Y-%m-%d", &t2);
  }

  // ---- 天気コード (ts[0]: 今日/明日/明後日) ----
  auto wxReset = [](WeatherDay &d) {
    d.cat[0] = '-'; d.cat[1] = '\0'; d.tmax = INT_MIN; d.tmin = INT_MIN; d.pop = -1;
  };
  wxReset(g_wx_today);
  wxReset(g_wx_tom);
  g_wx_now_temp = INT_MIN;
  JsonObject wxArea = ts[0]["areas"][0];
  strncpy(g_wx_today.cat, wxCat(wxArea["weatherCodes"][0]), sizeof(g_wx_today.cat) - 1);
  strncpy(g_wx_tom.cat,   wxCat(wxArea["weatherCodes"][1]), sizeof(g_wx_tom.cat) - 1);

  // ---- 気温 (ts[2]: 札幌・00:00=最低 / 09:00=最高) ----
  JsonArray tDefs = ts[2]["timeDefines"].as<JsonArray>();
  JsonArray temps = ts[2]["areas"][0]["temps"].as<JsonArray>();
  for (size_t i = 0; i < tDefs.size(); i++) {
    const char *td = tDefs[i];
    const char *tv = temps[i];
    if (!td || !tv || !tv[0]) continue;
    int val = atoi(tv);
    int hh = atoi(td + 11);  // "....T HH:.." の時
    if (todayStr[0] && strncmp(td, todayStr, 10) == 0) g_wx_now_temp = val;  // 今日の直近
    if (tomStr[0]   && strncmp(td, tomStr, 10) == 0) {
      if (hh < 6) g_wx_tom.tmin = val; else g_wx_tom.tmax = val;
    }
  }

  // ---- 降水確率 (ts[1]: 今日/明日の最大) ----
  JsonArray pDefs = ts[1]["timeDefines"].as<JsonArray>();
  JsonArray pops  = ts[1]["areas"][0]["pops"].as<JsonArray>();
  for (size_t i = 0; i < pDefs.size(); i++) {
    const char *pd = pDefs[i];
    const char *pv = pops[i];
    if (!pd || !pv || !pv[0]) continue;
    int v = atoi(pv);
    if (todayStr[0] && strncmp(pd, todayStr, 10) == 0 && v > g_wx_today.pop) g_wx_today.pop = v;
    if (tomStr[0]   && strncmp(pd, tomStr, 10) == 0 && v > g_wx_tom.pop)     g_wx_tom.pop = v;
  }

  if (getLocalTime(&t, 0)) snprintf(g_wx_upd, sizeof(g_wx_upd), "%02d:%02d", t.tm_hour, t.tm_min);
  g_wx_ok = true;
  Serial.printf("{\"log\":\"wx\",\"ok\":1,\"today\":\"%s\",\"tom\":\"%s\","
                "\"tom_max\":%d,\"tom_min\":%d,\"now\":%d,\"today_pop\":%d,\"tom_pop\":%d}\n",
                g_wx_today.cat, g_wx_tom.cat, g_wx_tom.tmax, g_wx_tom.tmin,
                g_wx_now_temp, g_wx_today.pop, g_wx_tom.pop);
}

// 状態遷移を 1 回だけログ出力 (NTP 同期確認・Wi-Fi デバッグ用)。
static void logWifiTransition(int from, int to) {
  if (from == to) return;
  if (to == WIFI_NTP_OK) {
    struct tm t;
    char ts[24] = "?";
    if (getLocalTime(&t, 0))
      snprintf(ts, sizeof(ts), "%04d-%02d-%02d %02d:%02d:%02d",
               t.tm_year + 1900, t.tm_mon + 1, t.tm_mday, t.tm_hour, t.tm_min, t.tm_sec);
    Serial.printf("{\"log\":\"wifi\",\"state\":%d,\"ssid\":\"%s\",\"rssi\":%d,"
                  "\"ip\":\"%s\",\"ntp_time\":\"%s\",\"txpower_q\":%d}\n",
                  to, WiFi.SSID().c_str(), WiFi.RSSI(),
                  WiFi.localIP().toString().c_str(), ts, (int)WiFi.getTxPower());
  } else {
    Serial.printf("{\"log\":\"wifi\",\"state\":%d,\"txpower_q\":%d}\n", to,
                  WiFi.getMode() == WIFI_OFF ? -1 : (int)WiFi.getTxPower());
  }
}

// ネットワークタスク (core 0 常駐)。Wi-Fi 接続・NTP・天気取得をここで行い、
// メインループ (core 1: 表示・センサ・JSON) をブロックしない。wifiMulti.run() や
// HTTPS は数秒ブロックするが core 0 内に閉じるためダッシュボードは滑らかなまま。
static void netTask(void *) {
  bool radio_was_off = false;   // 直近に Wi-Fi を落とした状態か (エッジ検出)
  for (;;) {
    // TIMER ページ表示中は Wi-Fi を落として省電力化。ページを戻すと再接続する。
    if (g_radio_off) {
      if (!radio_was_off) {
        WiFi.disconnect(true, false);   // 切断 + STA 停止
        WiFi.mode(WIFI_OFF);
        g_ntp_started = false;
        g_wifi_state  = WIFI_OFF_STATE;
        radio_was_off = true;
        Serial.println("{\"log\":\"radio\",\"iface\":\"wifi\",\"state\":\"off\"}");
      }
      vTaskDelay(pdMS_TO_TICKS(300));
      continue;
    }
    if (radio_was_off) {                 // TIMER ページを離れた → STA 再開
      radio_was_off = false;
      if (g_wifi_configured) { WiFi.mode(WIFI_STA); wifiLimitTx(); }
      Serial.println("{\"log\":\"radio\",\"iface\":\"wifi\",\"state\":\"on\"}");
    }

    if (!g_wifi_configured) { vTaskDelay(pdMS_TO_TICKS(1000)); continue; }

    const int prev_state = g_wifi_state;
    // 接続の前後で出力が戻っていないか毎回確かめる。下げられないときは送信しない。
    if (!wifiLimitTx()) {
      if (WiFi.status() == WL_CONNECTED) WiFi.disconnect(false, false);
      Serial.println("{\"log\":\"wifi\",\"ev\":\"txpower_hold\"}");
      vTaskDelay(pdMS_TO_TICKS(1000));
      continue;
    }
    if (WiFi.status() == WL_CONNECTED) {
      if (!g_ntp_started) {
        configTzTime("JST-9", "ntp.nict.jp", "pool.ntp.org");  // JST (UTC+9)
        g_ntp_started = true;
      }
      if (g_wifi_state < WIFI_CONNECTED_NO_NTP) g_wifi_state = WIFI_CONNECTED_NO_NTP;
      struct tm t;
      if (getLocalTime(&t, 0) && (t.tm_year + 1900) >= 2020) g_wifi_state = WIFI_NTP_OK;
      logWifiTransition(prev_state, g_wifi_state);

      // 天気: NTP 同期後、初回 + 30 分毎に取得 (HTTPS は数秒ブロック・core 0 内)。
      if (g_wifi_state == WIFI_NTP_OK &&
          (g_wx_last_ms == 0 || millis() - g_wx_last_ms >= WX_INTERVAL_MS)) {
        g_wx_last_ms = millis();
        fetchWeather();
        g_redraw = true;
      }
      vTaskDelay(pdMS_TO_TICKS(500));
    } else {
      g_ntp_started = false;
      if (g_wifi_state != WIFI_CONNECTING) {
        g_wifi_state = WIFI_CONNECTING;
        logWifiTransition(prev_state, g_wifi_state);
      }
      wifiMulti.run(8000);  // スキャン + 接続 (ブロックするが core 0 内に閉じる)
      vTaskDelay(pdMS_TO_TICKS(500));
    }
  }
}

// ---------------------------------------------------------------------------

void setup() {
  auto cfg = M5.config();
  M5.begin(cfg);
  M5.Display.setRotation(DISPLAY_ROTATION);  // 左 90° 回転 (既定1 → 0 / 縦 240×320)

  // オフスクリーン・スプライトを画面サイズで確保 (PSRAM)。
  g_canvas.setColorDepth(16);
  g_canvas.setPsram(true);
  g_canvas.createSprite(M5.Display.width(), M5.Display.height());
  g_canvas.fillScreen(COL_BG);
  g_canvas.setTextColor(COL_ACCENT, COL_BG);
  g_canvas.setTextSize(2);
  g_canvas.setCursor(6, 6);
  g_canvas.print("CoreS3 frontend");
  g_canvas.pushSprite(0, 0);

  // USB の送信領域を 1 行 (約 420 バイト) より十分大きくする。begin() より前に呼ぶこと。
  // 既定の 256 バイトのまま待ち時間 0 にすると、入りきらない行の残りが捨てられ、USB の行が
  // 255 文字前後で切れていた (0.9.1-ble の不具合・2026-12-09)。
  Serial.setTxBufferSize(4096);
  Serial.begin(115200);   // USB CDC
  // USB の相手が読んでいないとき (PC につないだがポートを開いていない等) に書き込みで待たない。
  // 既定は 1 回 100ms 待つため、送出が約 20 秒に 1 行まで落ちていた (2026-12-09)。
  // 読まれない分は送信領域があふれた時点で捨てる。
  Serial.setTxTimeoutMs(0);
  chain.begin(&Serial2, ENC_BAUD, PORT_C_RX, PORT_C_TX);  // Chain Encoder (Port C)
  Serial.printf("{\"log\":\"imu_init\",\"type\":%d}\n", (int)M5.Imu.getType());  // BMI270 確認

  // 地磁気 (BMM150) プローブ。CoreS3 の BMM150 は BMI270 の補助 I2C 配下のため
  // メインバスの i2cdetect には出ないが、M5Unified の getMag() 経由なら取得できる想定。
  // App16 星座盤の方位アライン用に、使えるかどうかをここで一度確定してログ出力する。
  {
    float mx = NAN, my = NAN, mz = NAN;
    M5.update();
    bool ok = M5.Imu.getMag(&mx, &my, &mz);
    // 全ゼロや NaN は「実データなし」とみなす (未初期化時に 0 が返ることがある)。
    bool has_data = ok && (isfinite(mx) && isfinite(my) && isfinite(mz)) &&
                    (mx != 0.0f || my != 0.0f || mz != 0.0f);
    g_mag_available = has_data;
    Serial.printf("{\"log\":\"mag_probe\",\"getmag_ok\":%d,\"has_data\":%d,"
                  "\"mx\":%.2f,\"my\":%.2f,\"mz\":%.2f}\n",
                  ok ? 1 : 0, has_data ? 1 : 0, mx, my, mz);
  }

  // 初期値
  g_r = { NAN, NAN, NAN, NAN, NAN, -1, -1, NAN };

  // INA226 ユニット種別を NVS から復元 (無ければ既定=1A番)。以降タッチで切替可能。
  g_prefs.begin("cores3", false);
  g_ina_unit = g_prefs.getInt("ina_unit", INA226_UNIT_DEFAULT);
  if (g_ina_unit < 0 || g_ina_unit >= INA226_UNIT_COUNT) g_ina_unit = INA226_UNIT_DEFAULT;

  // タイマーの最終プリセットを NVS から復元 (範囲外なら既定=90 分)。
  g_tm_preset = g_prefs.getInt("tm_preset", PRESET_DEFAULT);
  if (g_tm_preset < 0 || g_tm_preset >= PRESET_COUNT) g_tm_preset = PRESET_DEFAULT;

  delay(300);
  Wire.begin(PORT_A_SDA, PORT_A_SCL, 100000);  // 実機確定: SDA=G2 / SCL=G1
  ina226Init();  // Config + Calibration 書込み (電流/電力読取の前提)

  // Wi-Fi: secrets.h の AP 群を WiFiMulti に登録 (1 件でもあれば有効)。
  int aps = wifiRegisterAPs();
  g_wifi_configured = (aps > 0);
#ifdef BLE_POC_NO_WIFI
  g_wifi_configured = false;   // BLE 試作の切り分け用: Wi-Fi を使わない (2026-12-09)
#endif
  if (g_wifi_configured) { WiFi.mode(WIFI_STA); wifiLimitTx(); }
  Serial.printf("{\"log\":\"wifi_cfg\",\"ap_count\":%d,\"txpower_q\":%d}\n", aps,
                g_wifi_configured ? (int)WiFi.getTxPower() : -1);

  // ネットワーク処理は core 0 のバックグラウンドタスクへ (メインループを止めない)。
  // HTTPS/TLS でスタックを使うため余裕を持って 20KB 確保。
  xTaskCreatePinnedToCore(netTask, "net", 20480, nullptr, 1, nullptr, 0);

  // 指示のキューと、突入電流を読むタスク (loop と同じ core 1・優先度は loop より上。I2C の
  // 転送を待つ間は loop に実行が回る)。スピーカーの音量は控えめにする。
  g_cmd_q = xQueueCreate(8, sizeof(CmdLine));
  xTaskCreatePinnedToCore(capTask, "cap", 4096, nullptr, 2, nullptr, 1);
  M5.Speaker.setVolume(96);

  bleBegin();
}

// TIMER ページの出入りに合わせて I2C を停止/再開する (Wi-Fi は netTask が g_radio_off で切替)。
// TIMER 表示中は INA226/MLX などの I2C を止め、他ページへ戻すとバスを再初期化する。
static void updateRadioForPage() {
  bool want_off = (g_page == PAGE_TIMER);
  if (want_off == g_radio_off) return;   // 状態変化なし
  g_radio_off = want_off;                // netTask (Wi-Fi 側) もこのフラグを見る
  if (want_off) {
    if (capActive()) {                   // 突入電流の待機・記録を止めてからバスを放す
      g_cap_cancel = true;
      for (int k = 0; k < 50 && capActive(); k++) delay(2);
    }
    Wire.end();                          // I2C バス解放 (Port A センサ停止)
    Serial.println("{\"log\":\"radio\",\"iface\":\"i2c\",\"state\":\"off\"}");
  } else {
    Wire.begin(PORT_A_SDA, PORT_A_SCL, 100000);
    ina226Init();                        // Config + 現ユニットの CAL を再書込み
    g_last_scan_ms = 0;                  // 復帰直後に配線再列挙を促す
    Serial.println("{\"log\":\"radio\",\"iface\":\"i2c\",\"state\":\"on\"}");
  }
}

void loop() {
  M5.update();

  const uint32_t now = millis();

  // タッチ (左右スワイプでページ送り) を毎ループ処理し応答性を確保。
  // Wi-Fi 接続・NTP・天気取得は netTask (core 0) が担当しメインループを止めない。
  handleTouch();

  // CardputerZero からの指示 (USB の行・BLE の RX) と、突入電流の結果の送出。
  pollCommands();
  capSendNext(now);

  // TIMER ページ表示中は Wi-Fi/I2C を停止、他ページへ戻すと再接続 (省電力)。
  updateRadioForPage();

  // TIMER: RUNNING で残り 0 到達 → DONE (超過カウントへ)。
  if (g_page == PAGE_TIMER && g_tm_state == TM_RUNNING && tmRemainingMs() <= 0) {
    g_tm_state = TM_DONE;
  }

  // IMU 角度を毎ループ更新。水準器/下げ振りページは毎ループ描画で滑らかに動かす。
  updateAngles();
  if (g_redraw) {           // ページ切替・天気更新時は即時再描画してキビキビ動かす。
    g_redraw = false;
    drawCurrentPage();
  } else if (g_page == PAGE_LEVEL || g_page == PAGE_PLUMB || g_page == PAGE_TIMER) {
    drawCurrentPage();      // TIMER は秒送り/点滅のため毎ループ描画
  }

  // TIMER ページ中は I2C スキャン・センサ読取・JSON 送信を停止 (省電力)。表示は上で完了済み。
  if (g_radio_off) return;

  // 配線確認用: 2s 毎に I2C バスを再列挙 + INA226 ID を読取 + Chain ノード列挙。
  if (now - g_last_scan_ms >= SCAN_INTERVAL_MS && !capActive()) {
    g_last_scan_ms = now;
    i2cScanOn(PORT_A_SDA, PORT_A_SCL);
    uint16_t mfg = 0, die = 0;
    readWord16(INA226_ADDR, INA_REG_MFG_ID, mfg);  // 期待 0x5449 (TI)
    readWord16(INA226_ADDR, INA_REG_DIE_ID, die);  // 期待 0x2260
    Serial.printf("{\"log\":\"ina226_id\",\"mfg_id\":\"0x%04X\",\"die_id\":\"0x%04X\"}\n", mfg, die);

    uint16_t n = 0;
    chain_status_t st = chain.getDeviceNum(&n);
    if (st == CHAIN_OK) g_enc_num = (n <= ENC_MAX) ? n : ENC_MAX;
    Serial.printf("{\"log\":\"chain_enum\",\"status\":%d,\"enc_num\":%u}\n", (int)st, g_enc_num);

    // 各ノードの UID を採取 → 既知テーブルと突合し役割(色)を配線順非依存で確定。
    for (uint16_t id = 1; id <= g_enc_num && id <= ENC_MAX; id++) {
      uint8_t uid[4] = {0};
      bool ok = getEncoderUID4(id, uid);
      g_enc_uid_ok[id] = ok;
      if (ok) { memcpy(g_enc_uid[id], uid, 4); g_enc_ident[id] = resolveIdentity(uid); }
      else    { g_enc_ident[id] = -1; }
      Serial.printf("{\"log\":\"chain_uid\",\"id\":%u,\"ok\":%d,\"uid\":\"%02X%02X%02X%02X\","
                    "\"ident\":%d,\"name\":\"%s\"}\n",
                    id, ok ? 1 : 0, uid[0], uid[1], uid[2], uid[3], (int)g_enc_ident[id],
                    g_enc_ident[id] >= 0 ? ENC_IDENTITY[g_enc_ident[id]].name : "?");
    }
  }

  // ---- Chain Encoder の押下を短い間隔で読む (送信とは独立) ----
  if (g_enc_num > 0 && now - g_last_btn_poll_ms >= BTN_POLL_MS) {
    g_last_btn_poll_ms = now;
    for (uint16_t id = 1; id <= g_enc_num && id <= ENC_MAX; id++) {
      uint8_t b = 0;
      if (chain.getEncoderButtonStatus(id, &b, 20) != CHAIN_OK) continue;
      if (b && !g_enc_btn_now[id]) g_enc_press[id]++;   // 0→1 を 1 回と数える
      if (b) g_enc_btn_latch[id] = 1;
      g_enc_btn_now[id] = b;
    }
  }

  if (now - g_last_send_ms < SEND_INTERVAL_MS) return;
  g_last_send_ms = now;

  // ---- バッテリー (AXP2101 / M5.Power) ----
  g_r.bat_pct = M5.Power.getBatteryLevel();             // 0-100 (-1 unknown)
  g_r.bat_chg = (int)M5.Power.isCharging();             // -1 / 0 / 1
  {
    int mv = M5.Power.getBatteryVoltage();              // mV (0=unknown)
    g_r.bat_v = (mv > 0) ? mv / 1000.0f : NAN;
  }

  // ---- INA226 (校正済み: 電圧/電流/電力) ----
  // 突入電流の待機・記録中は I2C を専用タスクに任せ、ここでは読まない (値は NAN で送る)。
  const bool cap_busy = capActive();
  g_r.ina_v = g_r.ina_i = g_r.ina_p = NAN;
  uint16_t raw;
  // 動かしたままユニットを挿し直すと、INA226 側の校正値 (CAL) が 0 に戻り、電圧は出るのに電流と電力だけが
  // 0 になる。毎回 CAL を読み戻し、違っていたら設定と CAL を書き直す (0.10.1〜)。書き直した直後は変換が
  // 済んでいないので、数回は値を送らない。
  static uint8_t ina_settle = 0;
  if (!cap_busy && readWord16(INA226_ADDR, INA_REG_CAL, raw) && raw != INA226_UNITS[g_ina_unit].cal) {
    ina226Init();
    ina_settle = 3;
  }
  if (ina_settle > 0) {
    ina_settle--;
  } else if (!cap_busy) {
    if (readWord16(INA226_ADDR, INA_REG_BUS_V, raw))   g_r.ina_v = raw * 0.00125f;             // 1.25mV/bit
    if (readWord16(INA226_ADDR, INA_REG_CURRENT, raw)) g_r.ina_i = int16_t(raw) * INA226_UNITS[g_ina_unit].current_lsb;  // 符号付き
    if (readWord16(INA226_ADDR, INA_REG_POWER, raw))   g_r.ina_p = raw * INA226_UNITS[g_ina_unit].power_lsb;   // 符号なし
  }

  // ---- MLX90614 ----
  g_r.t_obj = g_r.t_amb = NAN;
  if (!cap_busy) {
    if (readWordLE(MLX_ADDR, MLX_REG_T_OBJ, raw)) g_r.t_obj = raw * 0.02f - 273.15f;
    if (readWordLE(MLX_ADDR, MLX_REG_T_AMB, raw)) g_r.t_amb = raw * 0.02f - 273.15f;
  }

  // ---- Chain Encoder (Port C UART・デイジーチェーン) ----
  // delta を積算して累積カウント(g_enc_count)を更新しつつ JSON 配列化。
  // device id は 1 始まり (id=1 が Master 直近のノード)。
  char encbuf[400];
  int off = snprintf(encbuf, sizeof(encbuf), "[");
  for (uint16_t id = 1; id <= g_enc_num && id <= ENC_MAX && off < (int)sizeof(encbuf) - 112; id++) {
    int16_t inc = 0;
    chain.getEncoderIncValue(id, &inc);     // 前回読取からの増分
    // btn = 前回送信から一度でも押されたら 1 (押下の取りこぼし防止のラッチ)。pc = 押下回数の累積。
    uint8_t btn = g_enc_btn_latch[id] | g_enc_btn_now[id];
    g_enc_btn_latch[id] = 0;
    g_enc_count[id] += inc;

    // ナビ用エンコーダ(id=1): メニューは開かない (開くのは画面上の ≡ バーのタップのみ)。
    // メニュー表示中だけ、回転=カーソル移動 / 押下=確定ジャンプ として使う。
    if (id == NAV_ENC_ID) {
      if (g_menu_open) {
        if (btn && !g_nav_btn_prev) {            // 押下=確定 (メニュー中のみ)
          g_page = g_menu_cursor; g_menu_open = false; g_redraw = true;
        }
        if (inc != 0) {                          // 回転=カーソル移動
          g_menu_cursor = (g_menu_cursor + (inc > 0 ? 1 : -1) + PAGE_COUNT) % PAGE_COUNT;
          g_redraw = true;
        }
      }
      g_nav_btn_prev = btn;
    }
    // 個体識別: role(R/B/…) と uid を併記 (受信側が配線順によらず個体を束ねられる)。
    char role = (g_enc_ident[id] >= 0) ? ENC_IDENTITY[g_enc_ident[id]].role : '?';
    off += snprintf(encbuf + off, sizeof(encbuf) - off,
                    "%s{\"id\":%u,\"role\":\"%c\",\"uid\":\"%02X%02X%02X%02X\","
                    "\"cnt\":%ld,\"delta\":%d,\"btn\":%u,\"pc\":%lu}",
                    id > 1 ? "," : "", id, role,
                    g_enc_uid[id][0], g_enc_uid[id][1], g_enc_uid[id][2], g_enc_uid[id][3],
                    (long)g_enc_count[id], inc, btn, (unsigned long)g_enc_press[id]);
  }
  snprintf(encbuf + off, sizeof(encbuf) - off, "]");

  // ---- 地磁気 (BMM150) ---- App16 星座盤の方位アライン用に CardputerZero へ流す。
  g_r.mx = g_r.my = g_r.mz = NAN;
  g_r.mag_ok = 0;
  if (g_mag_available) {
    float mx, my, mz;
    if (M5.Imu.getMag(&mx, &my, &mz)) {
      g_r.mx = mx; g_r.my = my; g_r.mz = mz; g_r.mag_ok = 1;
    }
  }
  // 水平面の簡易方位 (deg)。傾き補正なし・要キャリブレーション。受信側で使う目安。
  // 軸割当と符号は実機で要確認 (BMM150 の実装向きに依存)。
  float heading = NAN;
  if (g_r.mag_ok) {
    heading = atan2f(g_r.my, g_r.mx) * 57.29578f;
    if (heading < 0) heading += 360.0f;
  }

  // ---- 加速度 (BMI270) ---- App16 傾き補正用の重力ベクトル。
  // getMag と同じ M5Unified 共通フレーム・g 単位で raw のまま送る（符号反転は
  // 水準器ページ専用の ACC_SIGN を掛けない）。受信側で pitch/roll を求めて磁気を
  // 水平面へ補正する。軸割当は実機で要確認。
  float acx = NAN, acy = NAN, acz = NAN; int acc_ok = 0;
  {
    float ax, ay, az;
    if (M5.Imu.getAccel(&ax, &ay, &az)) { acx = ax; acy = ay; acz = az; acc_ok = 1; }
  }

  // ---- JSON 1 行送信 ----
  char buf[800];
  int blen = snprintf(buf, sizeof(buf),
           "{\"seq\":%lu,\"fw\":\"" FW_VERSION "\",\"ble\":{\"conn\":%d,\"mtu\":%u,\"fail\":%lu},"
           "\"bat\":{\"pct\":%d,\"chg\":%d,\"v\":%.2f},"
           "\"ina\":{\"v\":%.3f,\"i\":%.4f,\"p\":%.4f,\"unit\":\"%s\",\"avg\":%d},"
           "\"cap\":{\"st\":%d,\"id\":%lu},"
           "\"ncir\":{\"t_obj\":%.2f,\"t_amb\":%.2f},"
           "\"mag\":{\"ok\":%d,\"x\":%.2f,\"y\":%.2f,\"z\":%.2f,\"heading\":%.1f},"
           "\"acc\":{\"ok\":%d,\"x\":%.4f,\"y\":%.4f,\"z\":%.4f},"
           "\"enc\":%s}",
           (unsigned long)g_seq++, g_ble_conn ? 1 : 0, (unsigned)g_ble_mtu, (unsigned long)g_ble_fail,
           g_r.bat_pct, g_r.bat_chg, g_r.bat_v,
           g_r.ina_v, g_r.ina_i, g_r.ina_p, INA226_UNITS[g_ina_unit].name, INA_AVG_N[g_ina_avg],
           (int)g_cap_state, (unsigned long)g_cap_id, g_r.t_obj, g_r.t_amb,
           g_r.mag_ok, g_r.mx, g_r.my, g_r.mz, heading,
           acc_ok, acx, acy, acz, encbuf);
  Serial.println(buf);
  if (blen > 0 && blen < (int)sizeof(buf) - 1) {     // BLE には改行付きで同じ行を送る
    buf[blen] = '\n';
    bleSendLine(buf, blen + 1);
    buf[blen] = '\0';
  }

  // ---- 液晶 (現在ページを描画) ----
  drawCurrentPage();
}
