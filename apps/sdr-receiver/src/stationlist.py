"""既知局リスト（uConsole 版 BCL ログと同じ bcl_stations.yaml）を、周波数の一覧として読む。

1 周波数 1 行にして周波数の順に並べる。同じ周波数に複数の局があれば局名を「 / 」でつなぐ。
PyYAML は工場出荷のイメージに入っている（python3-yaml 6.0.2・2026-12-07 確認）。読めなくてもアプリは動き、
LIST 画面に理由を出す。
"""
from __future__ import annotations

import os

MW_MAX_KHZ = 1800          # これ未満は MW、以上は SW として扱う

_HERE = os.path.dirname(os.path.abspath(__file__))
SEARCH = [
    os.path.join(_HERE, "..", "data", "bcl_stations.yaml"),                 # .deb で入れた場所
    os.path.join(_HERE, "..", "bcl_log", "data", "bcl_stations.yaml"),      # リポジトリ（PC・開発中）
]


class Entry:
    __slots__ = ("freq_khz", "band", "name")

    def __init__(self, freq_khz: int, name: str):
        self.freq_khz = freq_khz
        self.band = "MW" if freq_khz < MW_MAX_KHZ else "SW"
        self.name = name


class StationList:
    def __init__(self, entries: list[Entry], error: str = ""):
        self.entries = entries
        self.error = error
        self._by_freq = {e.freq_khz: e for e in entries}

    def name_at(self, freq_khz: int) -> str:
        """その周波数ちょうどの局名（AM の同調は 9kHz・5kHz 刻みなのでずれは考えない）。無ければ空文字。"""
        e = self._by_freq.get(int(freq_khz))
        return e.name if e else ""

    def nearest(self, freq_khz: int) -> int:
        """周波数がいちばん近い行の番号（LIST を開いたときのカーソル位置）。"""
        if not self.entries:
            return 0
        return min(range(len(self.entries)), key=lambda i: abs(self.entries[i].freq_khz - freq_khz))


def from_data(data: dict) -> StationList:
    names: dict[int, list[str]] = {}
    for st in (data or {}).get("stations", []) or []:
        name = str(st.get("name", "")).strip()
        for fr in st.get("frequencies", []) or []:
            try:
                khz = int(round(float(fr.get("freq_khz"))))
            except (TypeError, ValueError):
                continue
            lst = names.setdefault(khz, [])
            if name and name not in lst:
                lst.append(name)
    return StationList([Entry(k, " / ".join(v)) for k, v in sorted(names.items())])


def load(path: str | None = None) -> StationList:
    paths = [path] if path else ([os.environ["SDR_STATIONS"]] if os.environ.get("SDR_STATIONS") else SEARCH)
    try:
        import yaml
    except ImportError:
        return StationList([], "PyYAML がありません")
    for p in paths:
        if os.path.isfile(p):
            try:
                with open(p, encoding="utf-8") as fh:
                    return from_data(yaml.safe_load(fh))
            except (OSError, yaml.YAMLError) as e:
                return StationList([], "局リストを読めません: %s" % type(e).__name__)
    return StationList([], "局リストがありません")
