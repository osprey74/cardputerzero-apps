"""既知局リスト（stationlist）と LIST 画面の操作の確認。実機不要。"""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
import radio  # noqa: E402
import sdr_receiver  # noqa: E402
import stationlist  # noqa: E402
from fb_ui import KEY  # noqa: E402


class StationListTest(unittest.TestCase):
    def test_bundled_yaml_loads(self):
        st = stationlist.load()                       # リポジトリの bcl_log/data/bcl_stations.yaml
        self.assertEqual(st.error, "")
        freqs = [e.freq_khz for e in st.entries]
        self.assertEqual(freqs, sorted(freqs))
        self.assertEqual(st.name_at(567), "NHK 札幌 第1")
        self.assertEqual(st.entries[0].band, "MW")
        self.assertEqual(next(e for e in st.entries if e.freq_khz == 3925).band, "SW")

    def test_shared_frequency_joins_names(self):
        st = stationlist.from_data({"stations": [
            {"name": "A", "frequencies": [{"freq_khz": 9410}]},
            {"name": "B", "frequencies": [{"freq_khz": 9410}, {"freq_khz": 747}]},
        ]})
        self.assertEqual([e.freq_khz for e in st.entries], [747, 9410])
        self.assertEqual(st.name_at(9410), "A / B")
        self.assertEqual(st.name_at(9415), "")
        self.assertEqual(st.nearest(9000), 1)

    def test_missing_file(self):
        st = stationlist.load("/nonexistent/stations.yaml")
        self.assertEqual(st.entries, [])
        self.assertTrue(st.error)


class ListViewTest(unittest.TestCase):
    def setUp(self):
        self.rx = radio.Receiver(radio.DemoSource, audio=False)
        self.st = stationlist.from_data({"stations": [
            {"name": "MW1", "frequencies": [{"freq_khz": 567}]},
            {"name": "SW1", "frequencies": [{"freq_khz": 3925}, {"freq_khz": 6055}]},
        ]})
        self.app = sdr_receiver.SdrApp(self.rx, None, self.st)
        self.rx.start = lambda: None                  # 受信は始めない（デバイスを開かない）

    def test_select_from_list_sets_band_freq_gain(self):
        self.app.set_view("LIST")                     # FM から開くと先頭
        self.assertEqual(self.app.cursor, 0)
        self.app.on_key(KEY["down"], False)
        self.app.on_key(KEY["enter"], False)
        self.assertEqual((self.app.view, self.rx.band[0], self.rx.freq_khz), ("RX", "SW", 3925))
        self.assertEqual(self.rx.gain_label(), "GAIN 43.9")
        self.assertEqual(self.app.station_name(), "SW1")
        self.app.set_view("LIST")                     # 開き直すと今の周波数の行
        self.assertEqual(self.app.cursor, 1)

    def test_encoder_in_list(self):
        self.app.set_view("LIST")
        self.app.on_encoder({"red_rot": 0, "blue_rot": 1, "red_press": 0, "blue_press": 0})
        self.assertEqual(self.app.cursor, 2)          # ページ送りは端で止まる
        self.app.on_encoder({"red_rot": 1, "blue_rot": 0, "red_press": 0, "blue_press": 0})
        self.assertEqual(self.app.cursor, 0)          # 1 局ずつは反対側へ回る
        self.app.on_encoder({"red_rot": -1, "blue_rot": 0, "red_press": 0, "blue_press": 0})
        self.app.on_encoder({"red_rot": 0, "blue_rot": 0, "red_press": 1, "blue_press": 0})
        self.assertEqual((self.app.view, self.rx.freq_khz), ("RX", 6055))

    def test_arrows_wrap_and_esc_returns(self):
        self.app.set_view("SCOPE")
        self.app.set_view("LIST")
        self.app.on_key(KEY["up"], False)            # 先頭で ↑ → 最下
        self.assertEqual(self.app.cursor, 2)
        self.app.on_key(KEY["down"], False)          # 最下で ↓ → 先頭
        self.assertEqual(self.app.cursor, 0)
        self.app.on_key(KEY["left"], False)          # ページ送りは端で止まる
        self.assertEqual(self.app.cursor, 0)
        self.app.on_key(KEY["esc"], False)           # 選局せずに開く前の画面へ
        self.assertEqual((self.app.view, self.rx.band[0], self.rx.freq_khz), ("SCOPE", "FM", 80400))

    def test_tab_cycles_three_views(self):
        seen = []
        for _ in range(3):
            self.app.on_key(KEY["tab"], False)
            seen.append(self.app.view)
        self.assertEqual(seen, ["SCOPE", "LIST", "RX"])


if __name__ == "__main__":
    unittest.main()
