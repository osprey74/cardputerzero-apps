"""BSAF v1 クライアントの中核（通信なし・標準ライブラリのみ）。

仕様: bsaf-protocol/docs/bsaf-spec-ja.md（v1）
  - タグ解析      parse_tags()           `bsaf:v1` と `type:`/`value:`/`time:`/`target:`/`source:`
  - Bot 定義      BotDef                 Bot 定義 JSON（bsaf_schema 1.0）の検証と表示ラベル
  - フィルタ      Settings / should_display   Bot ごと・タグごとの有効オプション（マルチセレクト）
  - 重複の折畳み  AlertStore             別の Bot から届いた type+value+time+target の一致を 1 件に

フィルタの既定は「すべて有効」（全国・全種別を受信）。Bot 定義が更新されて増えたオプションも
有効で追加し、追加されたことを知らせる（仕様「更新メカニズム」）。
"""
from __future__ import annotations

import json
import os
import re
import tempfile
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Iterable, Optional

CORE_TAGS = ("type", "value", "time", "target", "source")
FILTER_TAGS = ("type", "value", "target")
SUPPORTED_SCHEMA = "1."


# ---------------------------------------------------------------- タグ
def parse_tags(tags: Iterable[str]) -> Optional[dict]:
    """投稿の tags から BSAF v1 のタグを辞書にする。BSAF v1 でなければ None。

    コアタグ（type/value/time/target/source）が欠けていても辞書は返す（表示側で "?"）。
    同じプレフィックスが複数あれば最初のものを使う。
    """
    tags = list(tags or [])
    if "bsaf:v1" not in tags:
        return None
    out: dict = {}
    for t in tags:
        if not isinstance(t, str) or ":" not in t:
            continue
        k, v = t.split(":", 1)
        if k in CORE_TAGS and k not in out:
            out[k] = v
    return out


def parse_time(s: Optional[str]) -> Optional[datetime]:
    """ISO 8601（`2026-02-15T02:52:00Z` / 小数秒つき）を aware な UTC の datetime にする。"""
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def dedup_key(tags: dict) -> tuple:
    """重複判定のキー（仕様: type + value + time + target）。time は同じ時刻なら表記揺れを吸収。"""
    t = parse_time(tags.get("time"))
    tkey = t.isoformat() if t else tags.get("time")
    return (tags.get("type"), tags.get("value"), tkey, tags.get("target"))


# 実機の日本語フォント（Noto Sans CJK）に無い絵文字を取り除く（豆腐表示を避ける）。
_EMOJI = re.compile("[\U0001F000-\U0001FFFF☀-➿️‍⭐⭕]")


def clean_text(s: str) -> str:
    """絵文字を除き、行頭の余分な空白を詰める。"""
    s = _EMOJI.sub("", s or "")
    return "\n".join(line.strip() for line in s.splitlines())


# ---------------------------------------------------------------- Bot 定義
class BotDefError(ValueError):
    pass


@dataclass
class BotDef:
    """Bot 定義 JSON（bsaf_schema 1.0）。"""

    raw: dict
    handle: str
    did: str
    name: str
    self_url: str
    updated_at: str
    filters: list = field(default_factory=list)   # [{"tag","label","options":[{"value","label"}]}]

    @classmethod
    def from_json(cls, d: dict) -> "BotDef":
        if not isinstance(d, dict):
            raise BotDefError("JSON がオブジェクトではない")
        schema = str(d.get("bsaf_schema", ""))
        if not schema.startswith(SUPPORTED_SCHEMA):
            raise BotDefError(f"未対応の bsaf_schema: {schema!r}")
        bot = d.get("bot") or {}
        for k in ("handle", "did", "name"):
            if not bot.get(k):
                raise BotDefError(f"bot.{k} が無い")
        if not d.get("self_url") or not d.get("updated_at"):
            raise BotDefError("self_url / updated_at が無い")
        filters = []
        for f in d.get("filters") or []:
            tag = f.get("tag")
            opts = [o for o in (f.get("options") or []) if isinstance(o, dict) and "value" in o]
            if tag in FILTER_TAGS and opts:
                filters.append({"tag": tag, "label": f.get("label") or tag,
                                "options": [{"value": str(o["value"]),
                                             "label": str(o.get("label") or o["value"])}
                                            for o in opts]})
        return cls(raw=d, handle=bot["handle"], did=bot["did"], name=bot["name"],
                   self_url=d["self_url"], updated_at=d["updated_at"], filters=filters)

    def filter_for(self, tag: str) -> Optional[dict]:
        return next((f for f in self.filters if f["tag"] == tag), None)

    def label(self, tag: str, value: Optional[str]) -> str:
        """タグ値の表示ラベル（定義に無ければ値そのもの）。"""
        if value is None:
            return "?"
        f = self.filter_for(tag)
        if f:
            for o in f["options"]:
                if o["value"] == value:
                    return o["label"]
        return value

    def newer_than(self, other: "BotDef") -> bool:
        a, b = parse_time(self.updated_at), parse_time(other.updated_at)
        if a and b:
            return a > b
        return str(self.updated_at) > str(other.updated_at)


def load_bot_file(path: str) -> BotDef:
    with open(path, encoding="utf-8") as fh:
        return BotDef.from_json(json.load(fh))


# ---------------------------------------------------------------- フィルタ設定
class Settings:
    """Bot ごと・タグごとの有効オプション（マルチセレクト）と登録 Bot の定義を保存する。

    保存形式（~/.config/cardputerzero/bsaf_client.json）:
      {"bots": {did: {"def": <Bot 定義 JSON>, "enabled": {"type": [...], ...},
                      "known": {"type": [...], ...}}}}
    known = これまでに見たオプション。定義の更新で known に無い値が増えたら有効で追加する。
    """

    def __init__(self, path: Optional[str]):
        self.path = path
        self.bots: dict = {}            # did -> BotDef
        self.enabled: dict = {}         # did -> {tag: set(values)}
        self.known: dict = {}           # did -> {tag: set(values)}
        self.lock = threading.RLock()

    # -- 登録・更新 --
    def register(self, bd: BotDef) -> list:
        """Bot を登録（または定義を更新）する。返り値: 新しく増えたオプション [(tag, label)]。"""
        with self.lock:
            self.bots[bd.did] = bd
            en = self.enabled.setdefault(bd.did, {})
            kn = self.known.setdefault(bd.did, {})
            added = []
            for f in bd.filters:
                tag = f["tag"]
                vals = [o["value"] for o in f["options"]]
                if tag not in kn:                      # 初めての Bot/タグ → すべて有効
                    en[tag] = set(vals)
                    kn[tag] = set(vals)
                    continue
                for o in f["options"]:
                    if o["value"] not in kn[tag]:
                        en.setdefault(tag, set()).add(o["value"])
                        kn[tag].add(o["value"])
                        added.append((tag, o["label"]))
            return added

    def unregister(self, did: str) -> None:
        with self.lock:
            for m in (self.bots, self.enabled, self.known):
                m.pop(did, None)

    # -- 判定・操作 --
    def should_display(self, did: str, tags: dict) -> bool:
        """仕様のフィルタリングロジック: 定義されたフィルタごとに、タグ値が有効オプションに含まれること。

        登録されていない Bot の投稿は表示しない。定義に無い値（Bot が後で増やした値など）は
        定義が更新されるまで表示する（取りこぼし防止）。
        """
        with self.lock:
            bd = self.bots.get(did)
            if bd is None:
                return False
            for f in bd.filters:
                v = tags.get(f["tag"])
                if v is None:
                    continue
                if v not in self.known[did].get(f["tag"], ()):
                    continue
                if v not in self.enabled[did].get(f["tag"], ()):
                    return False
            return True

    def is_on(self, did: str, tag: str, value: str) -> bool:
        with self.lock:
            return value in self.enabled.get(did, {}).get(tag, ())

    def toggle(self, did: str, tag: str, value: str) -> bool:
        with self.lock:
            s = self.enabled.setdefault(did, {}).setdefault(tag, set())
            if value in s:
                s.discard(value)
                return False
            s.add(value)
            return True

    def set_all(self, did: str, tag: str, on: bool) -> None:
        with self.lock:
            bd = self.bots.get(did)
            f = bd.filter_for(tag) if bd else None
            if f:
                self.enabled[did][tag] = {o["value"] for o in f["options"]} if on else set()

    def count(self, did: str, tag: str) -> tuple:
        """(有効数, 全数)"""
        with self.lock:
            bd = self.bots.get(did)
            f = bd.filter_for(tag) if bd else None
            if not f:
                return 0, 0
            vals = [o["value"] for o in f["options"]]
            en = self.enabled.get(did, {}).get(tag, set())
            return sum(1 for v in vals if v in en), len(vals)

    # -- 保存・読込 --
    def to_json(self) -> dict:
        with self.lock:
            return {"bots": {did: {"def": bd.raw,
                                   "enabled": {t: sorted(v) for t, v in self.enabled[did].items()},
                                   "known": {t: sorted(v) for t, v in self.known[did].items()}}
                             for did, bd in self.bots.items()}}

    def load(self) -> bool:
        """保存済みの設定を読む。無い・壊れていれば False（呼び出し側が同梱定義で登録する）。"""
        if not self.path or not os.path.exists(self.path):
            return False
        try:
            with open(self.path, encoding="utf-8") as fh:
                data = json.load(fh)
            bots = {}
            for did, b in (data.get("bots") or {}).items():
                bd = BotDef.from_json(b["def"])
                bots[bd.did] = (bd, b.get("enabled") or {}, b.get("known") or {})
        except Exception:  # noqa: BLE001  壊れた設定は捨てて同梱定義から作り直す
            return False
        with self.lock:
            for did, (bd, en, kn) in bots.items():
                self.bots[did] = bd
                self.enabled[did] = {t: set(v) for t, v in en.items()}
                self.known[did] = {t: set(v) for t, v in kn.items()}
                self.register(bd)          # known に無いタグがあれば補う
        return bool(bots)

    def save(self) -> None:
        if not self.path:
            return
        d = os.path.dirname(self.path)
        os.makedirs(d, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=d, prefix=".bsaf_", suffix=".json")
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(self.to_json(), fh, ensure_ascii=False, indent=1)
        os.replace(tmp, self.path)


# ---------------------------------------------------------------- 受信した警報
@dataclass
class Alert:
    uri: str
    did: str
    text: str
    tags: dict
    created_at: str                     # 投稿時刻（ISO・UTC）
    received: float                     # 受信した時刻（time.time()）
    is_new: bool = False                # 起動後に新しく届いたもの（起動時の取り込みは False）
    dups: list = field(default_factory=list)   # 同じ内容を報告した別の Bot の Alert

    @property
    def key(self) -> tuple:
        return dedup_key(self.tags)

    @property
    def event_time(self) -> Optional[datetime]:
        return parse_time(self.tags.get("time")) or parse_time(self.created_at)


def _order(a: "Alert") -> tuple:
    """並び順: 発生時刻（time タグ）の新しい順。同じなら投稿時刻の新しい順。"""
    et = a.event_time
    return (et.timestamp() if et else 0.0, a.created_at)


class AlertStore:
    """受信した BSAF 投稿を保持する（新しい順）。

    - 発生時刻（time タグ）の新しい順に並べる
    - 同じ投稿（URI）は 1 回だけ
    - 別の Bot から届いた type+value+time+target の一致は、最初の 1 件に折り畳む（仕様 §4）
      同じ Bot の同じタグの投稿は別の情報（例: 別の火山の降灰予報）なので折り畳まない
    """

    def __init__(self, max_items: int = 300):
        self.max_items = max_items
        self.items: list = []           # Alert（新しい順）
        self.uris: set = set()
        self.lock = threading.Lock()
        self.version = 0

    def add(self, a: Alert) -> str:
        """返り値: "new"（新規）/ "dup"（別 Bot の重複として折り畳み）/ "seen"（受信済み）"""
        with self.lock:
            if a.uri in self.uris:
                return "seen"
            self.uris.add(a.uri)
            for b in self.items:
                if b.did != a.did and b.key == a.key and all(d.did != a.did for d in b.dups):
                    b.dups.append(a)
                    self.version += 1
                    return "dup"
            self.items.append(a)
            self.items.sort(key=_order, reverse=True)
            if len(self.items) > self.max_items:
                for old in self.items[self.max_items:]:
                    self.uris.discard(old.uri)
                del self.items[self.max_items:]
            self.version += 1
            return "new"

    def snapshot(self) -> list:
        with self.lock:
            return list(self.items)


# ---------------------------------------------------------------- 重大度（表示色）
_QUAKE = {"1": 0, "2": 0, "3": 1, "4": 2, "5-": 3, "5+": 3, "6-": 4, "6+": 4, "7": 4}
_LEVEL = {"cancelled": -1, "info": 0, "advisory": 1, "level2": 1, "level3": 2,
          "warning": 3, "level4": 3, "tropical-storm": 1, "strong": 2, "very-strong": 3,
          "severe-warning": 4, "violent": 4, "special-warning": 4, "level5": 4}


def severity(tags: dict) -> int:
    """-1=解除 / 0=情報 / 1=注意 / 2=やや強い / 3=警報 / 4=重大・特別（表示色に使う）。"""
    v = tags.get("value") or ""
    if tags.get("type") == "earthquake" and v in _QUAKE:
        return _QUAKE[v]
    if tags.get("type") in ("special-warning", "nankai-trough"):
        return 4
    return _LEVEL.get(v, 0)
