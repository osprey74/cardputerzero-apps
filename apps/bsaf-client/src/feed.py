"""Bluesky の公開 API から BSAF Bot の投稿を取る（標準ライブラリのみ・認証なし）。

  GET https://public.api.bsky.app/xrpc/app.bsky.feed.getAuthorFeed?actor=<did>&filter=posts_no_replies

- 登録 Bot ごとに interval 秒おきに取りに行く。前回から投稿が多く出ていたら、受信済みの投稿に
  行き当たるまでカーソルで最大 max_pages ページさかのぼる
- 起動直後の 1 回目は「履歴」として取り込む（is_new=False・通知しない）
- Bot 定義 JSON の self_url を def_interval 秒おきに取りに行き、updated_at が新しければ更新する
- 失敗しても止まらない（状態に記録して次の周期で再試行）

送るのは公開されている Bot の DID と Bot 定義の URL だけ（利用者の情報は送らない）。
"""
from __future__ import annotations

import json
import threading
import time
import urllib.parse
import urllib.request
from typing import Callable, Optional

from bsaf import Alert, AlertStore, BotDef, Settings, parse_tags

APPVIEW = "https://public.api.bsky.app"
USER_AGENT = "bsaf-client/0.1 (CardputerZero)"


def http_json(url: str, timeout: float = 15.0) -> dict:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT,
                                               "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def author_feed_url(did: str, limit: int, cursor: Optional[str] = None) -> str:
    q = {"actor": did, "limit": str(limit), "filter": "posts_no_replies"}
    if cursor:
        q["cursor"] = cursor
    return f"{APPVIEW}/xrpc/app.bsky.feed.getAuthorFeed?" + urllib.parse.urlencode(q)


def alerts_from_feed(data: dict, did: str, now: float) -> list:
    """getAuthorFeed の応答から、その Bot 自身の BSAF 投稿だけを Alert にする（リポスト・返信は除く）。"""
    out = []
    for it in data.get("feed") or []:
        if it.get("reason"):                       # リポスト
            continue
        post = it.get("post") or {}
        rec = post.get("record") or {}
        if rec.get("reply") or (post.get("author") or {}).get("did", did) != did:
            continue
        tags = parse_tags(rec.get("tags"))
        if tags is None:
            continue
        out.append(Alert(uri=post.get("uri", ""), did=did, text=rec.get("text", ""), tags=tags,
                         created_at=rec.get("createdAt") or post.get("indexedAt") or "",
                         received=now))
    return out


class FeedPoller:
    """登録 Bot の投稿を背景スレッドで取り続ける。"""

    def __init__(self, settings: Settings, store: AlertStore, *,
                 interval: float = 30.0, limit: int = 30, max_pages: int = 3,
                 def_interval: float = 12 * 3600.0,
                 fetch: Callable[[str], dict] = http_json,
                 on_alert: Optional[Callable[[Alert, str], None]] = None,
                 on_def_update: Optional[Callable[[BotDef, list], None]] = None):
        self.settings, self.store = settings, store
        self.interval, self.limit, self.max_pages = interval, limit, max_pages
        self.def_interval = def_interval
        self.fetch = fetch
        self.on_alert = on_alert
        self.on_def_update = on_def_update
        self.lock = threading.Lock()
        self.status: dict = {}          # did -> {"ok": bool, "t": 最終成功時刻, "err": str}
        self.primed: set = set()        # 1 回目の取り込みが済んだ did
        self.def_checked: dict = {}     # did -> 最後に定義を確認した時刻
        self.polls = 0
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    # -- 公開 API --
    def start(self) -> "FeedPoller":
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, name="bsaf-feed", daemon=True)
            self._thread.start()
        return self

    def poll_now(self) -> None:
        self._wake.set()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread is not None:
            self._thread.join(timeout=3.0)
            self._thread = None

    def summary(self) -> dict:
        """{"state": "wait"|"ok"|"partial"|"error", "last": 最終成功時刻, "err": 最初のエラー}"""
        with self.lock:
            st = dict(self.status)
        if not st:
            return {"state": "wait", "last": None, "err": ""}
        oks = [s for s in st.values() if s.get("ok")]
        last = max((s["t"] for s in st.values() if s.get("t")), default=None)
        err = next((s["err"] for s in st.values() if not s.get("ok") and s.get("err")), "")
        state = "ok" if len(oks) == len(st) else "partial" if oks else "error"
        return {"state": state, "last": last, "err": err}

    # -- 内部 --
    def _run(self) -> None:
        while not self._stop.is_set():
            self.poll_once()
            self._wake.wait(self.interval)
            self._wake.clear()

    def poll_once(self) -> None:
        with self.settings.lock:
            dids = list(self.settings.bots)
        for did in dids:
            if self._stop.is_set():
                return
            self._poll_bot(did)
            self._check_def(did)
        self.polls += 1

    def _poll_bot(self, did: str) -> None:
        now = time.time()
        first = did not in self.primed
        try:
            cursor, pages, fresh = None, 0, []
            while pages < self.max_pages:
                data = self.fetch(author_feed_url(did, self.limit, cursor))
                pages += 1
                got = alerts_from_feed(data, did, now)
                hit_seen = any(a.uri in self.store.uris for a in got)
                fresh.extend(got)
                cursor = data.get("cursor")
                if first or hit_seen or not cursor or not data.get("feed"):
                    break
            for a in sorted(fresh, key=lambda x: x.created_at):     # 古い順に入れる
                a.is_new = not first
                r = self.store.add(a)
                if r != "seen" and self.on_alert is not None and not first:
                    self.on_alert(a, r)
            self.primed.add(did)
            with self.lock:
                self.status[did] = {"ok": True, "t": now, "err": ""}
        except Exception as ex:  # noqa: BLE001  ネットワーク断・応答異常など
            with self.lock:
                prev = self.status.get(did, {})
                self.status[did] = {"ok": False, "t": prev.get("t"),
                                    "err": f"{type(ex).__name__}: {ex}"[:120]}

    def _check_def(self, did: str) -> None:
        now = time.time()
        if now - self.def_checked.get(did, 0.0) < self.def_interval:
            return
        self.def_checked[did] = now
        bd = self.settings.bots.get(did)
        if bd is None:
            return
        try:
            nb = BotDef.from_json(self.fetch(bd.self_url))
        except Exception:  # noqa: BLE001  取れなければ次の機会に
            return
        if nb.did != bd.did or not nb.newer_than(bd):
            return
        added = self.settings.register(nb)
        if self.on_def_update is not None:
            self.on_def_update(nb, added)
