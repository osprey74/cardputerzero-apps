# CoreS3 の自作ファームウェアで送信出力を技適の範囲に下げる（引き継ぎ）

2026-12-09 作成。CoreS3（ESP32-S3）向けの自作ファームウェアで、Wi-Fi（または BLE）を使うものに当てはまる。
元の作業は `cardputerzero-apps` の `firmware/cores3-frontend`（FW 0.9.3-ble・コミット 1994c91）。

## 結論

**Wi-Fi を使うファームウェアは、送信出力を明示的に 5dBm 以下に設定してから書き込み直す。**
ESP32-S3 の既定の出力は、CoreS3 の工事設計認証を超える。出力を指定していないファームウェアは、技適の範囲外で電波を出している。

## 根拠

| 項目 | 値 | 出典 |
|---|---|---|
| CoreS3 の認証 | 219-239073。BLE 0.0015W（1.5mW）、Wi-Fi 0.0005W／0.0003W（試験成績書では 11b・11g 0.5mW/MHz、11n 0.3mW/MHz） | 総務省 技適 DB・試験成績書 AIT23012901 |
| 許容偏差 | 2.4GHz 帯の小電力データ通信は **上限 20%・下限の定めなし** | 無線設備規則 第14条の表 八の項（三）（e-Gov で確認） |
| Wi-Fi の既定 | 最大 20dBm（100mW）。20MHz 幅で割っても約 5mW/MHz | Arduino-ESP32 の sdkconfig `CONFIG_ESP_PHY_MAX_WIFI_TX_POWER=20` |
| BLE の既定 | +9dBm（約 8mW） | Espressif: "Default : `ESP_PWR_LVL_P9` +9 dBm" |
| 試験時の設定 | メーカーのソフト（EspRFTestTool v2.8）で出力を絞って測っている | 試験成績書 |

- 無線設備規則: https://laws.e-gov.go.jp/law/325M50080000018 （Web 画面は JavaScript で表示されるため、本文は API `https://laws.e-gov.go.jp/api/1/lawdata/325M50080000018` で取れる）
- Espressif（ESP32-S3 Controller & HCI）: https://docs.espressif.com/projects/esp-idf/en/latest/esp32s3/api-reference/bluetooth/controller_vhci.html
- 総務省 技適マークの Q&A: https://www.tele.soumu.go.jp/j/adm/monitoring/summary/qa/giteki_mark/

## Wi-Fi だけを使うファームウェアの直し方（Arduino-ESP32 3.x）

設定値は `WIFI_POWER_5dBm`（約 3mW。20MHz 幅で約 0.16mW/MHz）。帯域内の山の部分の密度はこれより高いので、0.3mW/MHz に収まるかは推定。もっと下げても法令上の問題は無い（下限の定めなし）。

```cpp
#include <WiFi.h>

static const wifi_power_t WIFI_TX_LIMIT = WIFI_POWER_5dBm;

// 戻り値: 出力が上限以下だと確かめられたら true (Wi-Fi 停止中も true)
static bool wifiLimitTx() {
  if (WiFi.getMode() == WIFI_OFF) return true;
  if (WiFi.getTxPower() > WIFI_TX_LIMIT) WiFi.setTxPower(WIFI_TX_LIMIT);
  return WiFi.getTxPower() <= WIFI_TX_LIMIT;
}
```

- `WiFi.mode(WIFI_STA)` の**後**で呼ぶ。ドライバが動く前は `setTxPower()` が失敗し、`getTxPower()` は代わりに 19.5dBm（値 78）を返す（`WiFiGeneric.cpp`）
- **スキャン・接続（`WiFi.begin()`・`wifiMulti.run()`）の前に毎回**呼び、false なら送信しない（接続中なら `WiFi.disconnect()`）
- Wi-Fi を `WIFI_OFF` にしてから戻したときは設定が消えるので、かけ直す
- 確認用に、接続後の `WiFi.getTxPower()` をシリアルに出す。0.25dBm 単位なので **5dBm なら 20**
- ESP-IDF で書いている場合は `esp_wifi_start()` の後に `esp_wifi_set_max_tx_power(20)`（0.25dBm 単位）。menuconfig の `CONFIG_ESP_PHY_MAX_WIFI_TX_POWER` を下げる方法もある

## BLE も使う場合

NimBLE の `NimBLEDevice::setPower(0)` だけでは、読み直した「既定」が +9dBm のまま残った。次のように両方の API で設定し、読み直して確かめる。

- `esp_ble_tx_power_set_enhanced()` で DEFAULT・ADV・SCAN・INIT を `ESP_PWR_LVL_N0`（0dBm）に設定
- `esp_ble_tx_power_set()` で DEFAULT・ADV・SCAN を同じ値に設定
- `esp_ble_tx_power_get_enhanced()` で 4 種類とも 8（N0）以下を確認してから広告を始める
- 接続ごとの出力は接続時（`onConnect`）に `ESP_BLE_ENHANCED_PWR_TYPE_CONN` で設定して読み直し、下げられなければ切断する
- ESP32-S3 は 3dB 刻み。+3dBm（2.0mW）は上限 1.8mW を超えるので、0dBm にする

実装例は `cardputerzero-apps/firmware/cores3-frontend/src/main.cpp` の `bleLimitTx()`・`wifiLimitTx()`。

## 作業の手順

1. Wi-Fi・BLE を使っているファームウェアを洗い出す（`WiFi.`・`esp_wifi`・`NimBLE`・`BLEDevice` で検索）
2. 上記のとおり出力を設定し、確かめられないときは送信しない作りにする
3. 書き込み、起動ログで出力の読み値を確認する（Wi-Fi は 20、BLE は 8）
4. 動作を確かめる。出力を下げたので、アクセスポイントから遠い場所では接続が弱くなることがある
5. 直すまでは、そのファームウェアの CoreS3 で Wi-Fi・BLE を使わない

## 注意

- CoreS3 以外の機種（別の ESP32 機など）は認証の値が違う。その機種の工事設計認証の値で計算し直す
- 外付けアンテナなど、認証時と違うアンテナは使わない（認証は内蔵アンテナ 2.46dBi）
