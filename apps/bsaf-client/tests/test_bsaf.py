"""App05 BSAF クライアントの単体テスト（通信なし）。

python -m unittest discover -s apps/bsaf-client/tests
"""
from __future__ import annotations

import copy
import json
import os
import sys
import tempfile
import unittest

_APP = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(_APP, "src"))

from bsaf import (Alert, AlertStore, BotDef, BotDefError, Settings, clean_text,  # noqa: E402
                  dedup_key, load_bot_file, parse_tags, severity)
from feed import FeedPoller, alerts_from_feed  # noqa: E402

JMA = os.path.join(_APP, "bots", "jma-alert-bot.json")
KIKI = os.path.join(_APP, "bots", "bsaf-kikikuru-bot.json")


def tags(typ="earthquake", val="4", t="2026-11-30T11:40:00Z", tgt="jp-hokkaido"):
    return ["bsaf:v1", f"type:{typ}", f"value:{val}", f"time:{t}", f"target:{tgt}", "source:jma"]


def feed_item(did, n, tg, text="本文", created="2026-11-30T11:42:00Z", **extra):
    post = {"uri": f"at://{did}/app.bsky.feed.post/{n}", "author": {"did": did},
            "record": {"text": text, "createdAt": created, "tags": tg}}
    post["record"].update(extra)
    return {"post": post}


class TestTags(unittest.TestCase):
    def test_parse(self):
        t = parse_tags(tags() + ["extra:1", "value:9"])
        self.assertEqual(t["type"], "earthquake")
        self.assertEqual(t["value"], "4")              # 先に出たものを使う
        self.assertEqual(t["target"], "jp-hokkaido")
        self.assertNotIn("extra", t)

    def test_not_bsaf(self):
        self.assertIsNone(parse_tags(["type:earthquake"]))
        self.assertIsNone(parse_tags(None))

    def test_dedup_key_time_normalized(self):
        a = parse_tags(tags(t="2026-11-30T11:44:00Z"))
        b = parse_tags(tags(t="2026-11-30T11:44:00.000Z"))
        self.assertEqual(dedup_key(a), dedup_key(b))

    def test_clean_text(self):
        self.assertEqual(clean_text("🔴 地震情報\n ⚠️【警報】"), "地震情報\n【警報】")

    def test_severity(self):
        self.assertEqual(severity(parse_tags(tags(val="2"))), 0)
        self.assertEqual(severity(parse_tags(tags(val="5+"))), 3)
        self.assertEqual(severity(parse_tags(tags(typ="snow-warning", val="advisory"))), 1)
        self.assertEqual(severity(parse_tags(tags(typ="snow-warning", val="special-warning"))), 4)
        self.assertEqual(severity(parse_tags(tags(typ="tsunami", val="info"))), 0)
        self.assertEqual(severity(parse_tags(tags(typ="wind-warning", val="cancelled"))), -1)


class TestBotDef(unittest.TestCase):
    def test_bundled(self):
        for p in (JMA, KIKI):
            bd = load_bot_file(p)
            self.assertTrue(bd.did.startswith("did:plc:"))
            self.assertEqual({f["tag"] for f in bd.filters}, {"type", "value", "target"})
        bd = load_bot_file(JMA)
        self.assertEqual(bd.label("value", "5+"), "震度5強")
        self.assertEqual(bd.label("target", "jp-xx"), "jp-xx")

    def test_invalid(self):
        with open(JMA, encoding="utf-8") as fh:
            raw = json.load(fh)
        bad = copy.deepcopy(raw)
        bad["bsaf_schema"] = "2.0"
        with self.assertRaises(BotDefError):
            BotDef.from_json(bad)
        bad = copy.deepcopy(raw)
        del bad["bot"]["did"]
        with self.assertRaises(BotDefError):
            BotDef.from_json(bad)


class TestSettings(unittest.TestCase):
    def setUp(self):
        self.bd = load_bot_file(JMA)
        self.st = Settings(None)
        self.st.register(self.bd)
        self.did = self.bd.did

    def test_default_all_enabled(self):
        self.assertTrue(self.st.should_display(self.did, parse_tags(tags(tgt="jp-okinawa"))))
        self.assertEqual(self.st.count(self.did, "target"), (10, 10))

    def test_filter(self):
        self.st.toggle(self.did, "target", "jp-kanto")
        self.assertFalse(self.st.should_display(self.did, parse_tags(tags(tgt="jp-kanto"))))
        self.assertTrue(self.st.should_display(self.did, parse_tags(tags(tgt="jp-tohoku"))))
        self.st.set_all(self.did, "value", False)
        self.assertFalse(self.st.should_display(self.did, parse_tags(tags(tgt="jp-tohoku"))))

    def test_unknown_value_shown_and_unregistered_hidden(self):
        self.st.set_all(self.did, "target", False)
        # 定義に無い値（Bot が後で増やした地域など）は定義の更新まで表示する
        self.assertTrue(self.st.should_display(self.did, parse_tags(tags(tgt="jp-new"))))
        self.assertFalse(self.st.should_display("did:plc:other", parse_tags(tags())))

    def test_def_update_adds_enabled(self):
        self.st.toggle(self.did, "target", "jp-kanto")         # 利用者の選択は保たれる
        raw = copy.deepcopy(self.bd.raw)
        raw["updated_at"] = "2027-01-01T00:00:00Z"
        for f in raw["filters"]:
            if f["tag"] == "target":
                f["options"].append({"value": "jp-ogasawara", "label": "小笠原"})
        nb = BotDef.from_json(raw)
        self.assertTrue(nb.newer_than(self.bd))
        added = self.st.register(nb)
        self.assertEqual(added, [("target", "小笠原")])
        self.assertTrue(self.st.is_on(self.did, "target", "jp-ogasawara"))
        self.assertFalse(self.st.is_on(self.did, "target", "jp-kanto"))

    def test_save_load(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "cfg", "bsaf.json")
            st = Settings(p)
            st.register(self.bd)
            st.toggle(self.did, "type", "ashfall")
            st.save()
            st2 = Settings(p)
            self.assertTrue(st2.load())
            self.assertFalse(st2.is_on(self.did, "type", "ashfall"))
            self.assertTrue(st2.is_on(self.did, "type", "earthquake"))
            with open(p, "w") as fh:
                fh.write("{broken")
            self.assertFalse(Settings(p).load())


class TestStore(unittest.TestCase):
    def alert(self, did, n, created="2026-11-30T11:42:00Z", **kw):
        return Alert(uri=f"at://{did}/p/{n}", did=did, text="", tags=parse_tags(tags(**kw)),
                     created_at=created, received=0.0)

    def test_dedup_across_bots_only(self):
        s = AlertStore()
        self.assertEqual(s.add(self.alert("did:a", 1)), "new")
        self.assertEqual(s.add(self.alert("did:a", 1)), "seen")
        # 同じ Bot・同じタグ＝別の情報（例: 別の火山）→ 折り畳まない
        self.assertEqual(s.add(self.alert("did:a", 2)), "new")
        # 別の Bot・同じタグ → 重複として折り畳む
        self.assertEqual(s.add(self.alert("did:b", 9)), "dup")
        self.assertEqual(len(s.snapshot()), 2)
        self.assertEqual(sum(len(a.dups) for a in s.snapshot()), 1)

    def test_order_by_event_time(self):
        s = AlertStore()
        s.add(self.alert("did:a", 1, created="2026-11-30T11:10:00Z", t="2026-11-30T11:04:00Z"))
        s.add(self.alert("did:a", 2, created="2026-11-30T11:08:00Z", t="2026-11-30T11:05:00Z"))
        self.assertEqual([a.uri[-1] for a in s.snapshot()], ["2", "1"])

    def test_order_and_limit(self):
        s = AlertStore(max_items=3)
        for i in range(5):
            s.add(self.alert("did:a", i, created=f"2026-11-30T11:4{i}:00Z",
                             t=f"2026-11-30T11:4{i}:00Z", val=str(i)))
        snap = s.snapshot()
        self.assertEqual([a.uri[-1] for a in snap], ["4", "3", "2"])


class TestFeed(unittest.TestCase):
    def setUp(self):
        self.bd = load_bot_file(JMA)
        self.did = self.bd.did
        self.st = Settings(None)
        self.st.register(self.bd)
        self.store = AlertStore()
        self.posts = [feed_item(self.did, 1, tags(), created="2026-11-30T11:00:00Z")]
        self.got = []

    def fetch(self, url):
        if url == self.bd.self_url:
            return self.bd.raw
        return {"feed": list(reversed(self.posts)), "cursor": None}

    def test_alerts_from_feed_filters(self):
        data = {"feed": [feed_item(self.did, 1, tags()),
                         feed_item(self.did, 2, ["type:earthquake"]),          # BSAF でない
                         feed_item(self.did, 3, tags(), reply={"root": {}}),   # 返信
                         dict(feed_item(self.did, 4, tags()), reason={"$type": "repost"}),
                         feed_item("did:plc:other", 5, tags())]}               # 他人の投稿
        out = alerts_from_feed(data, self.did, 0.0)
        self.assertEqual([a.uri.rsplit("/", 1)[1] for a in out], ["1"])

    def test_first_poll_is_history_then_new(self):
        p = FeedPoller(self.st, self.store, fetch=self.fetch,
                       on_alert=lambda a, r: self.got.append((a.uri, r, a.is_new)))
        p.poll_once()
        self.assertEqual(len(self.store.snapshot()), 1)
        self.assertEqual(self.got, [])                          # 起動時の取り込みは通知しない
        self.assertFalse(self.store.snapshot()[0].is_new)
        self.posts.append(feed_item(self.did, 2, tags(val="5+"), created="2026-11-30T11:05:00Z"))
        p.poll_once()
        self.assertEqual(self.got, [(f"at://{self.did}/app.bsky.feed.post/2", "new", True)])
        self.assertEqual(p.summary()["state"], "ok")

    def test_error_state(self):
        def boom(url):
            raise OSError("network down")
        p = FeedPoller(self.st, self.store, fetch=boom)
        p.poll_once()
        s = p.summary()
        self.assertEqual(s["state"], "error")
        self.assertIn("network down", s["err"])

    def test_def_update(self):
        raw = copy.deepcopy(self.bd.raw)
        raw["updated_at"] = "2027-01-01T00:00:00Z"
        raw["filters"][0]["options"].append({"value": "new-type", "label": "新種別"})
        updates = []
        p = FeedPoller(self.st, self.store,
                       fetch=lambda u: raw if u == self.bd.self_url else {"feed": []},
                       on_def_update=lambda bd, added: updates.append(added))
        p.poll_once()
        self.assertEqual(updates, [[("type", "新種別")]])
        p.poll_once()                                            # 間隔内は再確認しない
        self.assertEqual(len(updates), 1)


if __name__ == "__main__":
    unittest.main()
