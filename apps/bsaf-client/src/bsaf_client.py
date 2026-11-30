#!/usr/bin/env python3
"""App05 BSAF 防災受信クライアント（CardputerZero・320×170 フレームバッファ UI）。

BSAF v1（bsaf-protocol）のタグ付き投稿を Bluesky の公開 API から受け取り、Bot 定義 JSON から
組み立てたフィルタ（種別・程度・地域のマルチセレクト）に合うものを表示する。
既定は全国・全種別。受信のみで、Bluesky への投稿・ログインはしない。

画面: 一覧 → Enter 詳細 / Tab フィルタ設定（Bot → タグ → 選択肢）
キー: F/X 選択・スクロール / Enter 決定・切替 / Esc 戻る / Tab 設定 / R 今すぐ取得 /
      A 全部有効 / N 全部無効（選択肢の画面）/ S 画面保存 / Q 終了

使い方:
  python3 bsaf_client.py                           # 実機（ランチャーから起動）
  python3 bsaf_client.py --demo --headless --script "3 shot /tmp/a.png; 4 quit"
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone

from PIL import Image, ImageDraw

_HERE = os.path.dirname(os.path.abspath(__file__))
for p in (os.path.join(_HERE, "..", "..", "..", "shared"), os.path.join(_HERE, "..", "shared")):
    if os.path.isdir(p):
        sys.path.insert(0, os.path.abspath(p))
sys.path.insert(0, _HERE)

from fb_ui import KEY, THEME, common_args, font, footer, header, new_canvas, run, text_w, truncate  # noqa: E402
from bsaf import (Alert, AlertStore, BotDef, Settings, clean_text, load_bot_file,  # noqa: E402
                  parse_time, severity)
from feed import FeedPoller, http_json  # noqa: E402

BODY_TOP, BODY_BOTTOM = 17, 156
SEV_COLOR = {-1: THEME["dim"], 0: (150, 170, 200), 1: THEME["warn"], 2: (255, 150, 60),
             3: THEME["bad"], 4: (230, 90, 230)}
TAG_TITLE = {"type": "種別", "value": "程度", "target": "地域"}
DEFAULT_CFG = os.path.expanduser("~/.config/cardputerzero/bsaf_client.json")
BOTS_DIR = os.path.join(_HERE, "..", "bots")


def local_dt(dt):
    return dt.astimezone() if dt else None


def fmt_time(dt) -> str:
    dt = local_dt(dt)
    return dt.strftime("%m/%d %H:%M") if dt else "--/-- --:--"


def wrap(fnt, text: str, width: int) -> list:
    """日本語向けの文字単位の折り返し（改行は保持）。"""
    out = []
    for para in text.split("\n"):
        line = ""
        for ch in para:
            if text_w(fnt, line + ch) > width and line:
                out.append(line)
                line = ch
            else:
                line += ch
        out.append(line)
    return out


def short_label(s: str) -> str:
    """一覧用に括弧書きを省く（例: 注意報級（暴風・波浪等） → 注意報級）。"""
    for op in ("（", "("):
        i = s.find(op)
        if i > 0:
            return s[:i].rstrip()
    return s


def first_line(a: Alert) -> str:
    """一覧の 2 行目に出す本文の冒頭（見出し【…】や空行を飛ばす）。"""
    lines = [s for s in clean_text(a.text).split("\n") if s]
    for s in lines[1:] + lines[:1]:
        if not s.startswith("出典") and not s.startswith("（出典"):
            return s
    return ""


class BsafApp:
    def __init__(self, settings: Settings, store: AlertStore, poller: FeedPoller,
                 log_dir: str | None):
        self.st, self.store, self.poller = settings, store, poller
        self.log_dir = log_dir
        self.view = "LIST"                 # LIST / DETAIL / BOTS / TAGS / OPTS
        self.sel_uri = None
        self.top = 0
        self.scroll = 0                    # 詳細のスクロール行
        self.bot_i = self.tag_i = self.opt_i = 0
        self.opt_top = 0
        self.dirty_settings = False
        self.seen_version = -1
        self.last_sec = 0
        self.msg, self.msg_until, self.msg_color = "", 0.0, THEME["fg"]
        self.unread: set = set()           # 新着で未読の URI

    # ---- データ ----
    def visible(self) -> list:
        return [a for a in self.store.snapshot() if self.st.should_display(a.did, a.tags)]

    def bot(self, did):
        return self.st.bots.get(did)

    def bots(self) -> list:
        return sorted(self.st.bots.values(), key=lambda b: b.name)

    def flash(self, text: str, color=None, sec: float = 4.0) -> None:
        self.msg, self.msg_until, self.msg_color = text, time.time() + sec, color or THEME["fg"]

    # ---- 受信の通知（feed のスレッドから呼ばれる） ----
    def on_alert(self, a: Alert, result: str) -> None:
        shown = self.st.should_display(a.did, a.tags)
        self.write_log(a, result, shown)
        if result == "new" and shown:
            self.unread.add(a.uri)
            bd = self.bot(a.did)
            t = a.tags
            label = (f"{bd.label('type', t.get('type'))} {bd.label('value', t.get('value'))} "
                     f"{bd.label('target', t.get('target'))}") if bd else t.get("type", "")
            self.flash("新着: " + label, SEV_COLOR.get(severity(t), THEME["fg"]), 8.0)

    def on_def_update(self, bd: BotDef, added: list) -> None:
        self.dirty_settings = True
        self.save_settings()
        msg = f"Bot 定義を更新: {bd.name}"
        if added:
            msg += f"（{len(added)} 項目を追加・有効）"
        self.flash(msg, THEME["accent"], 8.0)

    def write_log(self, a: Alert, result: str, shown: bool) -> None:
        if not self.log_dir:
            return
        try:
            os.makedirs(self.log_dir, exist_ok=True)
            bd = self.bot(a.did)
            rec = {"received": datetime.fromtimestamp(a.received, timezone.utc).isoformat(),
                   "uri": a.uri, "bot": bd.handle if bd else a.did, "tags": a.tags,
                   "created_at": a.created_at, "result": result, "shown": shown, "text": a.text}
            path = os.path.join(self.log_dir, time.strftime("bsaf_%Y%m%d.jsonl"))
            with open(path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
        except OSError:
            pass

    def save_settings(self) -> None:
        if self.dirty_settings:
            try:
                self.st.save()
                self.dirty_settings = False
            except OSError as ex:
                self.flash(f"設定を保存できない: {ex}", THEME["bad"])

    # ---- fb_ui から呼ばれる ----
    def on_key(self, code: int, repeat: bool):
        up, down = code == KEY["up"], code == KEY["down"]
        if self.view == "LIST":
            return self.key_list(code, up, down, repeat)
        if self.view == "DETAIL":
            if up or down:
                self.scroll = max(0, self.scroll + (-1 if up else 1))
                return True
            if not repeat and code in (KEY["esc"], KEY["enter"], KEY["left"]):
                self.view = "LIST"
                return True
            return False
        return self.key_settings(code, up, down, repeat)

    def key_list(self, code, up, down, repeat):
        items = self.visible()
        if up or down:
            if items:
                i = self.index_of(items)
                i = min(max(i + (-1 if up else 1), 0), len(items) - 1)
                self.sel_uri = items[i].uri
            return True
        if repeat:
            return False
        if code in (KEY["enter"], KEY["right"]) and items:
            a = items[self.index_of(items)]
            self.sel_uri = a.uri
            self.unread.discard(a.uri)
            self.scroll = 0
            self.view = "DETAIL"
        elif code == KEY["tab"]:
            self.view = "BOTS"
        elif code == KEY["r"]:
            self.poller.poll_now()
            self.flash("取得中…", THEME["accent"], 2.0)
        else:
            return False
        return True

    def key_settings(self, code, up, down, repeat):
        bots = self.bots()
        if not bots:
            if code in (KEY["esc"], KEY["tab"]):
                self.view = "LIST"
            return True
        self.bot_i = min(self.bot_i, len(bots) - 1)
        bd = bots[self.bot_i]
        tags = [f["tag"] for f in bd.filters]
        if self.view == "BOTS":
            if up or down:
                self.bot_i = (self.bot_i + (-1 if up else 1)) % len(bots)
                return True
            if repeat:
                return False
            if code in (KEY["enter"], KEY["right"]) and tags:
                self.view, self.tag_i = "TAGS", 0
            elif code in (KEY["esc"], KEY["tab"], KEY["left"]):
                self.save_settings()
                self.view = "LIST"
            else:
                return False
            return True
        if self.view == "TAGS":
            if up or down:
                self.tag_i = (self.tag_i + (-1 if up else 1)) % len(tags)
                return True
            if repeat:
                return False
            if code in (KEY["enter"], KEY["right"]):
                self.view, self.opt_i, self.opt_top = "OPTS", 0, 0
            elif code in (KEY["esc"], KEY["left"]):
                self.view = "BOTS"
            elif code == KEY["tab"]:
                self.save_settings()
                self.view = "LIST"
            else:
                return False
            return True
        # OPTS
        self.tag_i = min(self.tag_i, len(tags) - 1)
        f = bd.filters[self.tag_i]
        opts = f["options"]
        if up or down:
            self.opt_i = (self.opt_i + (-1 if up else 1)) % len(opts)
            return True
        if repeat:
            return False
        if code in (KEY["enter"], KEY["space"]):
            self.st.toggle(bd.did, f["tag"], opts[self.opt_i]["value"])
            self.dirty_settings = True
        elif code in (KEY["a"], KEY["n"]):
            self.st.set_all(bd.did, f["tag"], code == KEY["a"])
            self.dirty_settings = True
        elif code in (KEY["esc"], KEY["left"]):
            self.save_settings()
            self.view = "TAGS"
        elif code == KEY["tab"]:
            self.save_settings()
            self.view = "LIST"
        else:
            return False
        return True

    def index_of(self, items) -> int:
        for i, a in enumerate(items):
            if a.uri == self.sel_uri:
                return i
        return 0

    def tick(self) -> bool:
        dirty = False
        if self.store.version != self.seen_version:
            self.seen_version = self.store.version
            dirty = True
        sec = int(time.time())
        if sec != self.last_sec:
            self.last_sec = sec
            dirty = True
        return dirty

    def close(self) -> None:
        self.poller.stop()
        self.save_settings()

    # ---- 描画 ----
    def render(self) -> Image.Image:
        img, d = new_canvas()
        items = self.visible()
        s = self.poller.summary()
        if s["state"] == "wait":
            right, rcol = "接続中…", THEME["dim"]
        elif s["state"] == "error":
            right, rcol = "受信できない", THEME["bad"]
        else:
            last = time.strftime("%H:%M:%S", time.localtime(s["last"])) if s["last"] else ""
            right = ("一部失敗 " if s["state"] == "partial" else "") + last
            rcol = THEME["warn"] if s["state"] == "partial" else THEME["dim"]
        title = {"LIST": f"BSAF 防災  {len(items)}件", "DETAIL": "BSAF 詳細",
                 "BOTS": "フィルタ設定", "TAGS": "フィルタ設定", "OPTS": "フィルタ設定"}[self.view]
        header(d, title)
        fm = font(11, "mono")
        d.text((320 - 4 - text_w(fm, right), 2), right, font=fm, fill=rcol)
        if self.view == "LIST":
            self.draw_list(d, items)
            hint = "F/X 選択 Enter 詳細 Tab フィルタ R 今すぐ取得 Q 終了"
        elif self.view == "DETAIL":
            hint = self.draw_detail(d, items)
        else:
            hint = self.draw_settings(d)
        if time.time() < self.msg_until:
            footer(d, "")
            f = font(10)
            d.text((4, 157), truncate(f, self.msg, 312), font=f, fill=self.msg_color)
        elif s["state"] == "error" and self.view == "LIST":
            footer(d, "通信エラー: " + s["err"])
        else:
            footer(d, hint)
        return img

    def draw_list(self, d: ImageDraw.ImageDraw, items) -> None:
        if not items:
            s = self.poller.summary()
            msg = ("受信待ち…" if s["state"] == "wait" else
                   "表示する情報がありません（Tab でフィルタ設定）" if self.store.snapshot() else
                   "情報がありません")
            d.text((8, 64), msg, font=font(12), fill=THEME["dim"])
            return
        row_h, rows = 28, 5
        i = self.index_of(items)
        if self.sel_uri is None:
            self.sel_uri = items[0].uri
        if i < self.top:
            self.top = i
        elif i >= self.top + rows:
            self.top = i - rows + 1
        self.top = max(0, min(self.top, max(0, len(items) - rows)))
        fb, fs, fm = font(12, "bold"), font(10), font(10, "mono")
        for k, a in enumerate(items[self.top:self.top + rows]):
            y = BODY_TOP + 1 + k * row_h
            bd = self.bot(a.did)
            t = a.tags
            if a.uri == self.sel_uri:
                d.rectangle((0, y, 317, y + row_h - 2), fill=THEME["sel"])
            col = SEV_COLOR.get(severity(t), THEME["fg"])
            d.rectangle((2, y + 2, 5, y + row_h - 4), fill=col)
            tm = fmt_time(a.event_time)
            d.text((9, y + 1), tm, font=fm, fill=THEME["dim"])
            x = 9 + text_w(fm, tm) + 6
            typ = bd.label("type", t.get("type")) if bd else t.get("type", "?")
            val = bd.label("value", t.get("value")) if bd else t.get("value", "?")
            tgt = bd.label("target", t.get("target")) if bd else t.get("target", "?")
            right = short_label(val) + (f" +{len(a.dups)}" if a.dups else "")
            rw = text_w(fs, right)
            d.text((314 - rw, y + 1), right, font=fs, fill=col)
            name = truncate(fb, typ, 314 - rw - 6 - x)
            d.text((x, y - 1), name, font=fb, fill=THEME["fg"])
            if a.uri in self.unread:
                d.text((x + text_w(fb, name) + 3, y + 1), "NEW", font=fm, fill=THEME["new"])
            line2 = f"{tgt}  {first_line(a)}"
            d.text((9, y + 13), truncate(fs, line2, 305), font=fs, fill=THEME["dim"])
        if len(items) > rows:
            h = BODY_BOTTOM - BODY_TOP - 2
            bh = max(8, h * rows // len(items))
            by = BODY_TOP + 1 + (h - bh) * self.top // max(1, len(items) - rows)
            d.rectangle((318, by, 319, by + bh), fill=THEME["dim"])

    def draw_detail(self, d: ImageDraw.ImageDraw, items) -> str:
        a = next((x for x in items if x.uri == self.sel_uri), None) or \
            next((x for x in self.store.snapshot() if x.uri == self.sel_uri), None)
        if a is None:
            self.view = "LIST"
            return ""
        bd = self.bot(a.did)
        t = a.tags
        col = SEV_COLOR.get(severity(t), THEME["fg"])
        fb, fs = font(12, "bold"), font(11)
        typ = bd.label("type", t.get("type")) if bd else t.get("type", "?")
        val = bd.label("value", t.get("value")) if bd else t.get("value", "?")
        tgt = bd.label("target", t.get("target")) if bd else t.get("target", "?")
        d.rectangle((0, BODY_TOP, 4, BODY_TOP + 29), fill=col)
        d.text((8, BODY_TOP - 1), truncate(fb, f"{typ}  {val}", 306), font=fb, fill=col)
        meta = f"{tgt}  発生 {fmt_time(a.event_time)}  投稿 {fmt_time(parse_time(a.created_at))}"
        d.text((8, BODY_TOP + 14), truncate(font(10), meta, 306), font=font(10), fill=THEME["dim"])
        lines = wrap(fs, clean_text(a.text), 306)
        top, lh = BODY_TOP + 31, 14
        rows = (BODY_BOTTOM - top) // lh
        self.scroll = max(0, min(self.scroll, max(0, len(lines) - rows)))
        for k, s in enumerate(lines[self.scroll:self.scroll + rows]):
            d.text((8, top + k * lh), s, font=fs, fill=THEME["fg"])
        if len(lines) > rows:
            h = BODY_BOTTOM - top
            bh = max(8, h * rows // len(lines))
            by = top + (h - bh) * self.scroll // max(1, len(lines) - rows)
            d.rectangle((318, by, 319, by + bh), fill=THEME["dim"])
        src = bd.name if bd else a.did
        if a.dups:
            src += f"・他{len(a.dups)}件の Bot も報告"
        return f"{src}  F/X スクロール Esc 戻る"

    def draw_settings(self, d: ImageDraw.ImageDraw) -> str:
        bots = self.bots()
        fb, fs, fm = font(12, "bold"), font(11), font(10, "mono")
        if not bots:
            d.text((8, 64), "登録された Bot がありません", font=fs, fill=THEME["dim"])
            return "Esc 戻る"
        self.bot_i = min(self.bot_i, len(bots) - 1)
        bd = bots[self.bot_i]
        if self.view == "BOTS":
            d.text((6, BODY_TOP), "Bot（Enter でフィルタ）", font=font(10), fill=THEME["dim"])
            for k, b in enumerate(bots):
                y = BODY_TOP + 16 + k * 30
                if k == self.bot_i:
                    d.rectangle((0, y - 1, 319, y + 27), fill=THEME["sel"])
                d.text((6, y - 1), truncate(fb, b.name, 308), font=fb, fill=THEME["fg"])
                parts = []
                for f in b.filters:
                    on, n = self.st.count(b.did, f["tag"])
                    parts.append(f"{TAG_TITLE.get(f['tag'], f['tag'])} {on}/{n}")
                d.text((6, y + 13), truncate(font(10), f"@{b.handle}  " + "  ".join(parts), 308),
                       font=font(10), fill=THEME["dim"])
            return "F/X 選択 Enter 開く Esc 一覧へ（設定は保存）"
        tags = bd.filters
        self.tag_i = min(self.tag_i, len(tags) - 1)
        if self.view == "TAGS":
            d.text((6, BODY_TOP), truncate(font(10), bd.name, 308), font=font(10), fill=THEME["dim"])
            for k, f in enumerate(tags):
                y = BODY_TOP + 16 + k * 20
                if k == self.tag_i:
                    d.rectangle((0, y - 1, 319, y + 17), fill=THEME["sel"])
                on, n = self.st.count(bd.did, f["tag"])
                d.text((6, y), f"{f['label']}（{f['tag']}）", font=fs, fill=THEME["fg"])
                cnt = f"{on}/{n}"
                d.text((314 - text_w(fm, cnt), y + 2), cnt, font=fm,
                       fill=THEME["good"] if on == n else THEME["warn"] if on else THEME["bad"])
            return "F/X 選択 Enter 開く Esc 戻る Tab 一覧へ"
        # OPTS
        f = tags[self.tag_i]
        opts = f["options"]
        self.opt_i = min(self.opt_i, len(opts) - 1)
        on, n = self.st.count(bd.did, f["tag"])
        d.text((6, BODY_TOP), truncate(font(10), f"{f['label']}  有効 {on}/{n}", 308),
               font=font(10), fill=THEME["dim"])
        row_h, rows, top = 15, 8, BODY_TOP + 14
        if self.opt_i < self.opt_top:
            self.opt_top = self.opt_i
        elif self.opt_i >= self.opt_top + rows:
            self.opt_top = self.opt_i - rows + 1
        for k, o in enumerate(opts[self.opt_top:self.opt_top + rows]):
            idx = self.opt_top + k
            y = top + k * row_h
            if idx == self.opt_i:
                d.rectangle((0, y - 1, 317, y + row_h - 2), fill=THEME["sel"])
            ison = self.st.is_on(bd.did, f["tag"], o["value"])
            d.rectangle((6, y + 2, 15, y + 11), outline=THEME["line"],
                        fill=THEME["good"] if ison else None)
            if ison:
                d.line((8, y + 7, 10, y + 9, 14, y + 3), fill=THEME["bg"], width=2)
            d.text((22, y - 1), truncate(fs, o["label"], 200), font=fs,
                   fill=THEME["fg"] if ison else THEME["dim"])
            d.text((314 - text_w(fm, o["value"]), y + 1), truncate(fm, o["value"], 90), font=fm,
                   fill=THEME["dim"])
        if len(opts) > rows:
            h = BODY_BOTTOM - top
            bh = max(8, h * rows // len(opts))
            by = top + (h - bh) * self.opt_top // max(1, len(opts) - rows)
            d.rectangle((318, by, 319, by + bh), fill=THEME["dim"])
        return "F/X 選択 Enter 切替 A 全部 N なし Esc 戻る"


# ---- 起動時の Bot 登録 ----
def setup_settings(path: str | None, bots_dir: str) -> Settings:
    """保存済みの設定を読む。無ければ同梱の Bot 定義（bots/*.json）を登録する（すべて有効）。

    同梱の定義が保存済みのものより新しければ、そちらで更新する（増えた選択肢は有効で追加）。
    """
    st = Settings(path)
    loaded = st.load()
    for p in sorted(glob.glob(os.path.join(bots_dir, "*.json"))):
        try:
            bd = load_bot_file(p)
        except Exception as ex:  # noqa: BLE001
            print(f"# bot definition skipped {p}: {ex}", file=sys.stderr)
            continue
        cur = st.bots.get(bd.did)
        if not loaded or cur is None:
            if loaded and cur is None:
                continue                     # 利用者が外した Bot は戻さない
            st.register(bd)
        elif bd.newer_than(cur):
            st.register(bd)
    return st


# ---- PC での確認用の疑似データ ----
DEMO = [
    # (分前, bot, type, value, target, text)
    (2, "jma", "earthquake", "4", "jp-hokkaido",
     "🔴 地震情報\n30日20時40分ころ、胆振地方中東部で地震\nマグニチュード：5.1（深さ約30km）\n最大震度：4\n津波の心配なし\n（出典：気象庁）"),
    (15, "kiki", "snow-warning", "warning", "jp-hokkaido",
     "⚠️【大雪警報・注意報】大雪警報\n\n北海道の12市町村に大雪警報が発表されました。\nレベル：警報級\n\n主な量的予想:\n・12時間降雪量 40cm\n\n対象市町村: 札幌市、小樽市、石狩市、当別町、ほか8市町村\n\n出典: 気象庁 https://www.jma.go.jp/bosai/warning/"),
    (40, "jma", "tsunami", "advisory", "jp-tohoku",
     "🟠 津波注意報\n岩手県、宮城県に津波注意報が発表されました。\n海の中や海岸付近は危険です。\n（出典：気象庁）"),
    (75, "kiki", "dense-fog-warning", "advisory", "jp-nagano",
     "⚠️【濃霧警報・注意報】濃霧注意報\n\n長野県の21市町村に濃霧注意報が発表されました。\nレベル：注意報級\n\n出典: 気象庁 https://www.jma.go.jp/bosai/warning/"),
    (120, "jma", "ashfall", "info", "jp-kyushu",
     "🟡 降灰予報（定時）\n現在、霧島山（新燃岳）は噴火警戒レベル２（火口周辺規制）です。\n（出典：気象庁）"),
    (180, "jma", "earthquake", "2", "jp-kanto",
     "🔵 地震情報\n30日17時52分ころ、茨城県南部で地震\nマグニチュード：3.9（深さ約50km）\n最大震度：2\n（出典：気象庁）"),
]
DEMO_LIVE = [
    (6, "jma", "earthquake", "5+", "jp-kanto",
     "🔴 地震情報\n30日21時03分ころ、千葉県北西部で地震\nマグニチュード：5.8（深さ約60km）\n最大震度：5強\n津波の心配なし\n（出典：気象庁）"),
]


def demo_fetch(bots_dir: str):
    """疑似の getAuthorFeed（起動から DEMO_LIVE の秒数で新着が届く）。"""
    defs = {}
    for p in glob.glob(os.path.join(bots_dir, "*.json")):
        bd = load_bot_file(p)
        defs["jma" if "jma" in bd.handle else "kiki"] = bd
    t0 = datetime.now(timezone.utc)
    start = time.time()

    def post(i, ago, key, typ, val, tgt, text):
        bd = defs[key]
        ct = t0 - timedelta(minutes=ago)
        ev = (ct - timedelta(minutes=2)).replace(second=0, microsecond=0)
        return {"post": {"uri": f"at://{bd.did}/app.bsky.feed.post/demo{i}",
                         "author": {"did": bd.did},
                         "record": {"text": text, "createdAt": ct.isoformat().replace("+00:00", "Z"),
                                    "tags": ["bsaf:v1", f"type:{typ}", f"value:{val}",
                                             f"time:{ev.isoformat().replace('+00:00', 'Z')}",
                                             f"target:{tgt}", "source:jma"]}}}

    def fetch(url: str) -> dict:
        for key, bd in defs.items():
            if url == bd.self_url:
                return bd.raw
        el = time.time() - start
        feed = []
        for i, (ago, key, *rest) in enumerate(DEMO):
            if f"actor={urlq(defs[key].did)}" in url:
                feed.append(post(i, ago, key, *rest))
        for j, (sec, key, *rest) in enumerate(DEMO_LIVE):
            if el >= sec and f"actor={urlq(defs[key].did)}" in url:
                feed.insert(0, post(100 + j, -(el - sec) / 60, key, *rest))
        return {"feed": feed}
    return fetch


def urlq(s: str) -> str:
    import urllib.parse
    return urllib.parse.quote(s, safe="")


def main() -> None:
    ap = argparse.ArgumentParser(description="App05 BSAF disaster alert client (CardputerZero)")
    ap.add_argument("--interval", type=float, default=30.0, help="取得間隔[秒]（既定 30）")
    ap.add_argument("--config", default=DEFAULT_CFG, help="フィルタ設定の保存先")
    ap.add_argument("--bots-dir", default=BOTS_DIR, help="同梱の Bot 定義 JSON のフォルダ")
    ap.add_argument("--log-dir", default=os.path.expanduser("~/bsaf_logs"),
                    help="受信ログ（JSON Lines）の保存先。空文字で保存しない")
    ap.add_argument("--demo", action="store_true", help="疑似データで動かす（PC での画面確認用）")
    common_args(ap, "bsaf")
    args = ap.parse_args()

    cfg = None if args.demo else args.config
    st = setup_settings(cfg, args.bots_dir)
    store = AlertStore()
    poller = FeedPoller(st, store, interval=2.0 if args.demo else args.interval,
                        fetch=demo_fetch(args.bots_dir) if args.demo else http_json)
    app = BsafApp(st, store, poller, None if args.demo or not args.log_dir else args.log_dir)
    app.dirty_settings = cfg is not None and not os.path.exists(cfg)
    app.save_settings()
    poller.on_alert = app.on_alert
    poller.on_def_update = app.on_def_update
    poller.start()
    run(app, args)


if __name__ == "__main__":
    main()
