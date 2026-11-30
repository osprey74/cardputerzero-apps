#!/usr/bin/env python3
"""App 16 星座盤 ― Python サイドカー（Scene JSON 出力）。

天体計算・投影・色/サイズ決定を Python 側で行い、320×170 のデバイス座標プリミティブ
（Scene）を JSON 1 行で stdout に出す。Rust/LVGL UI はこれを読んで四角・線・文字を
描くだけ（薄い実装）。

CardputerZero 実機では: 時刻=RTC(RX8130CE)/NTP/GNSS、位置=AT6668 GNSS、方位=内蔵
BMM150 を入力にして本サイドカーが Scene を吐き、Rust UI が描画する構成。実機到着前は
方位を CoreS3 の BMM150（USB CDC）で先行検証する（--mag-port）。

方式A（自機の向きを画面上=12 時方向に固定して全天図を回転）:
  --heading D   固定方位 D[deg] で回転（回転の見え方を PC 確認）
  --mag-port P  CoreS3 の BMM150 をライブ読取して回転（未指定なら OS 既定ポート）

使い方:
  python stellar_sidecar.py                      # 現在時刻・札幌の Scene を 1 行 JSON 出力
  python stellar_sidecar.py --dt 2026-07-08T03:30 --lat 35.68 --lon 139.77
  python stellar_sidecar.py --interval 30        # 30 秒ごとに 1 行ずつ出力（JSON Lines）
  python stellar_sidecar.py --heading 120        # 方位 120° を上に固定して静止描画
  python stellar_sidecar.py --interval 1 --mag-port COM5 --declination -9  # CoreS3 実方位で回転
  python stellar_sidecar.py --interval 0.2       # 較正/取付は ~/.config/cardputerzero/stellar_map.json から
  python stellar_sidecar.py --no-planets --mag-view 4.0

個体・取付依存の設定（ハードアイアン較正・姿勢オフセット・観測地・ポート）は
JSON 設定ファイル（既定 ~/.config/cardputerzero/stellar_map.json）に置ける。
CLI 引数が設定ファイルを上書きする。例は config/stellar_map.json.example。

出力は JSON Lines（1 フレーム=1 行）。UI 側は行単位で読み最新フレームを描く。

HDMI 出力（App16 HDMI フルスクリーンモード）:
  UI が HDMI の接続を検出すると stdin に `hdmi on 1920 1080` を送る。以後、通常の LCD 用
  フレームに加えて `"kind":"hdmi"` の詳細 Scene を --hdmi-interval 秒ごと（観測地が変わった
  ときは即時）に別の行で出す。`hdmi off` で止める。PC での確認は `--hdmi 1920x1080`。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import time
from datetime import datetime, timedelta

_HERE = os.path.dirname(os.path.abspath(__file__))
_APP = os.path.dirname(_HERE)
_REPO = os.path.dirname(os.path.dirname(_APP))
for p in (_REPO, os.path.join(_APP, "tools")):
    if p not in sys.path:
        sys.path.insert(0, p)

from shared.star_catalog import (build_hdmi_scene, build_list_scene,  # noqa: E402
                                 build_plist_scene, build_pzoom_scene, build_scene,
                                 build_zoom_scene, compute_sky, compute_sky_hdmi,
                                 julian_date, load_catalog,
                                 load_constellation_groups, load_constellation_lines,
                                 load_constellation_names, load_dso, lst_deg,
                                 radec_to_altaz)
from shared.star_catalog.scene import messier_only  # noqa: E402


# GNSS から時刻が取れているときの UTC 供給元と時差（make_gnss が設定する）。
_CLOCK = {"utc_fn": None, "tz": 9.0}

DEFAULT_LAT, DEFAULT_LON = 43.06, 141.35      # 観測地の既定（札幌）


def _now_local():
    # サイドカーは実時間で動く。GNSS の UTC が取れていればそれを優先し（RTC／NTP が
    # 合っていない屋外でも正しい星空になる）、無ければシステム時計を使う。
    fn = _CLOCK["utc_fn"]
    utc = fn() if fn is not None else None
    if utc is not None:
        return (utc + timedelta(hours=_CLOCK["tz"])).replace(microsecond=0)
    return datetime.now().replace(microsecond=0)


# 個体・取付依存の永続設定（ハードアイアン較正・姿勢オフセット・観測地など）の既定パス。
# HANDOFF §3 App16 の想定に合わせた per-device 設定。CLI 引数が設定ファイルを上書きする。
_DEFAULT_CFG = os.path.expanduser("~/.config/cardputerzero/stellar_map.json")

# 設定ファイルで指定できるキー（argparse の dest 名と一致させる）。
_CFG_KEYS = {"lat", "lon", "tz", "mag_view", "mag_port", "declination", "mirror_ew",
             "heading_offset", "heading_alpha", "heading_invert", "no_tilt", "accel_gate",
             "enc_sensitivity", "enc_source", "enc_port",
             "mag_offset_x", "mag_offset_y", "mag_offset_z",
             "mag_span_x", "mag_span_y", "mag_span_z",
             "mag_ellipsoid_offset", "mag_ellipsoid_matrix",
             "mag_source", "iio_mag_signs", "iio_acc_signs", "ephem", "gnss",
             "hdmi_interval", "hdmi_mag", "hdmi_heading"}


def _load_config(argv) -> tuple[dict, str]:
    """`--config <path>`（無ければ既定パス）から JSON 設定を読む。無ければ空 dict。"""
    path = _DEFAULT_CFG
    if "--config" in argv:
        i = argv.index("--config")
        if i + 1 < len(argv):
            path = os.path.expanduser(argv[i + 1])
    if os.path.exists(path):
        try:
            with open(path, encoding="utf-8") as fh:
                data = json.load(fh)
            return {k: v for k, v in data.items() if k in _CFG_KEYS}, path
        except Exception as ex:  # noqa: BLE001
            print(f"# config load failed {path}: {ex}", file=sys.stderr)
    return {}, path


_EPHEM_FN = {}


def _pick_ephem(args):
    """惑星・月の計算関数を選ぶ（プロセス内で 1 回だけ決める）。

    --ephem lite     : 標準ライブラリのみの軽量計算（`ephem_lite`・暦ファイル不要）
    --ephem skyfield : Skyfield＋DE421（`ephem`・高精度。DE421 が無ければ自動ダウンロード）
    --ephem auto     : Skyfield が導入済みで DE421 が data/raw/ に**既にある**ときだけ Skyfield、
                       それ以外は軽量計算（実機で勝手にダウンロードを始めないため）
    """
    mode = getattr(args, "ephem", None) or "auto"
    if mode in _EPHEM_FN:
        return _EPHEM_FN[mode]
    use_sky = mode == "skyfield"
    if mode == "auto":
        import importlib.util
        use_sky = (importlib.util.find_spec("skyfield") is not None
                   and os.path.exists(os.path.join(args.data, "raw", "de421.bsp")))
    if use_sky:
        from ephem import sky_bodies
        name = "skyfield"
    else:
        from ephem_lite import sky_bodies
        name = "lite"
    print(f"# planets/moon: {name}", file=sys.stderr)
    _EPHEM_FN[mode] = sky_bodies
    return sky_bodies


def make_gnss(args):
    """GNSS リーダを起動して返す（使わない・使えない場合は None）。

    --gnss auto（既定）は、CardputerZero 固有の 5V 出力制御とシリアルがある機体でだけ試す。
    Cap LoRa-1262 が付いていなければ 20 秒で自動停止し、5V 出力も元に戻る。
    --gnss grove は、Grove ポートに挿した GPS ユニットを使う（Grove 側の 5V 出力を入れる）。
    """
    if getattr(args, "gnss", "auto") == "off" or args.dt:
        return None
    try:
        from shared.gnss_at6668 import EXT_5V, GROVE_5V, GnssReader, available
    except Exception as ex:  # noqa: BLE001
        print(f"# gnss disabled: {ex}", file=sys.stderr)
        return None
    power = GROVE_5V if args.gnss == "grove" else EXT_5V
    if not available(power_path=power):
        return None
    g = GnssReader(power_path=power).start()
    _CLOCK["utc_fn"] = g.utc_now
    _CLOCK["tz"] = args.tz
    return g


def resolve_location(args) -> str:
    """観測地を決める。優先順位: CLI／設定ファイル > 前回の GNSS 測位 > 既定（札幌）。

    （GNSS が測位できれば、実行中に apply_gnss がさらに上書きする。）
    返り値は由来を表す文字列（"config"／"last"／"default"）。
    """
    if args.lat is not None and args.lon is not None:
        return "config"
    try:
        from shared.gnss_at6668 import load_last_fix
        last = load_last_fix()
    except Exception:  # noqa: BLE001
        last = None
    if last:
        args.lat, args.lon = float(last["lat"]), float(last["lon"])
        return "last"
    args.lat, args.lon = DEFAULT_LAT, DEFAULT_LON
    return "default"


def apply_gnss(args, gsrc, loc, scache, bcache) -> dict:
    """GNSS の測位結果を観測地へ反映し、Scene の meta に載せる状態を返す。

    位置が変わったら恒星・惑星のキャッシュを捨てる（次フレームで再計算）。
    """
    if gsrc is None:
        return {"state": "off", "source": loc["source"]}
    snap = gsrc.snapshot()
    if snap["state"] != loc.get("gnss_state"):          # 状態の変化だけログに残す（位置は出さない）
        loc["gnss_state"] = snap["state"]
        print(f"# gnss: {snap['state']}" + (f" ({snap['error']})" if snap.get("error") else ""),
              file=sys.stderr)
    if snap["state"] == "fix" and snap.get("lat") is not None:
        if abs(snap["lat"] - args.lat) > 0.005 or abs(snap["lon"] - args.lon) > 0.005:
            args.lat, args.lon = snap["lat"], snap["lon"]
            if scache is not None:
                scache["sky"] = scache["t"] = None
            if bcache is not None:
                bcache["bodies"] = bcache["t"] = None
        loc["source"] = "gnss"
    if snap["state"] in ("search", "fix"):
        loc["gnss_seen"] = True
    # stalled: 待っても NMEA が来なかった、または届いていた NMEA が途絶えた（画面で警告する）。
    # 起動直後の受信待ち（nodata・エラー無し）とは区別する。
    stalled = snap["state"] == "nodata" and (bool(snap.get("error")) or loc.get("gnss_seen", False))
    return {"state": snap["state"], "source": loc["source"], "sats": snap.get("sats"),
            "time": gsrc.utc_now() is not None, "stalled": stalled}


def _get_bodies(args, bcache, dt_local):
    """惑星・月を返す（bodies-interval 秒キャッシュ）。--no-planets や計算失敗時は None。"""
    if args.no_planets:
        return None
    now = time.monotonic()
    if (bcache is not None and bcache.get("bodies") is not None
            and bcache.get("t") is not None
            and now - bcache["t"] < args.bodies_interval):
        return bcache["bodies"]
    try:
        sky_bodies = _pick_ephem(args)
        dt_utc = dt_local - timedelta(hours=args.tz)
        bodies = sky_bodies(dt_utc, args.lat, args.lon, args.data)
        if bcache is not None:
            bcache["bodies"] = bodies
            bcache["t"] = now
        return bodies
    except Exception as ex:  # noqa: BLE001
        print(f"# planets/moon disabled: {ex}", file=sys.stderr)
        return None


def _bright_star_catalog(cat, groups, mag_cut=1.5):
    """1 等星（mag<=1.5 の命名星）を [{name,hip,ra,dec,mag,group}] で返す（明るい順）。

    group=その星が構成星に含まれる星座グループ（拡大時に星座線/名を出すため）。無ければ None。
    """
    hip2grp = {}
    for g in groups:
        for a, b in g["pairs"]:
            hip2grp.setdefault(a, g)
            hip2grp.setdefault(b, g)
    out, seen = [], set()
    for name, idx in getattr(cat, "named", {}).items():
        st = cat.stars[idx]
        if st.mag > mag_cut or st.hip in seen:
            continue
        seen.add(st.hip)
        out.append({"name": name, "hip": st.hip, "ra": st.ra_deg, "dec": st.dec_deg,
                    "mag": st.mag, "group": hip2grp.get(st.hip)})
    out.sort(key=lambda s: s["mag"])
    return out


def _lst_now(args, dt_local):
    dt_utc = dt_local - timedelta(hours=args.tz)
    return lst_deg(julian_date(dt_utc.year, dt_utc.month, dt_utc.day,
                               dt_utc.hour, dt_utc.minute, dt_utc.second), args.lon)


def _bodies_list(bodies):
    """bodies dict → 惑星/月リスト [{name,alt,az,mag,kind}]（PLIST/PZOOM 用）。"""
    out = []
    if not bodies:
        return out
    for p in bodies.get("planets", []):
        out.append({"name": p["name"], "alt": p["alt"], "az": p["az"],
                    "mag": p.get("mag", 0.0), "kind": "planet"})
    mo = bodies.get("moon")
    if mo:
        out.append({"name": "Moon", "alt": mo["alt"], "az": mo["az"],
                    "mag": mo.get("mag", -12.7), "kind": "moon"})
    return out


def build_once(args, cat, lines, dsos, hsrc=None, bcache=None, scache=None,
               cnames=None) -> dict:
    dt_local = datetime.fromisoformat(args.dt) if args.dt else _now_local()

    # 恒星・星座線・DSO・星座名の alt/az は heading 非依存で重い→sky-interval 秒キャッシュ。
    # 毎フレームは build_scene が alt/az→画素の投影（heading 回転）だけ回す。
    now = time.monotonic()
    if (scache is not None and scache.get("sky") is not None
            and scache.get("t") is not None
            and now - scache["t"] < args.sky_interval):
        sky = scache["sky"]
    else:
        sky = compute_sky(dt_local, args.tz, args.lat, args.lon, cat=cat,
                          lines=lines, dsos=dsos, cnames=cnames, mag_view=args.mag_view)
        if scache is not None:
            scache["sky"] = sky
            scache["t"] = now

    bodies = _get_bodies(args, bcache, dt_local)
    # 方位: ライブソース優先 → 無ければ None（未ロック時は 0=北上にフォールバック）。
    heading = hsrc.heading() if hsrc is not None else None
    if heading is None:
        heading = 0.0
    return build_scene(dt_local, args.tz, args.lat, args.lon, cat=cat,
                       lines=lines, dsos=dsos, bodies=bodies,
                       mag_view=args.mag_view, mirror_ew=args.mirror_ew,
                       heading=heading, sky=sky)


_NO_INPUT = {"red_rot": 0, "blue_rot": 0, "red_press": 0, "blue_press": 0}


class StdinNav:
    """UI（キーボード）からの操作を標準入力の行で受ける（CZ 単体・エンコーダ無し用）。

    UI がサイドカーを子プロセス起動し、キー名（enter/tab/up/down/esc）を 1 行ずつ
    stdin へ書く。パイプ運用（stdin=/dev/null）では即 EOF でスレッド終了＝無害。
    """

    def __init__(self):
        import collections
        self._q = collections.deque()
        self._lock = threading.Lock()
        self.hdmi = None                        # HDMI の出力先 (w, h)。None なら出さない
        self._t = threading.Thread(target=self._run, name="stdin-nav", daemon=True)
        self._t.start()

    def _run(self):
        try:
            while True:
                line = sys.stdin.readline()
                if line == "":
                    break                       # EOF
                ev = line.strip().lower()
                if ev.startswith("hdmi"):           # "hdmi on W H" / "hdmi off"
                    self.hdmi = _parse_hdmi_cmd(ev)
                    continue
                if ev:
                    with self._lock:
                        self._q.append(ev)
        except Exception:  # noqa: BLE001
            pass

    def drain(self):
        with self._lock:
            out = list(self._q)
            self._q.clear()
        return out


def _parse_hdmi_cmd(ev: str):
    """`hdmi on 1920 1080` → (1920, 1080)、`hdmi off` や不正な値 → None。"""
    parts = ev.split()
    if len(parts) >= 4 and parts[1] == "on":
        try:
            w, h = int(parts[2]), int(parts[3])
        except ValueError:
            return None
        if 320 <= w <= 7680 and 240 <= h <= 4320:
            return (w, h)
    return None


def build_hdmi_frame(args, cat, lines, dsos, dso_names, cnames, bcache, size) -> dict:
    """HDMI 用の詳細 Scene を組む（向きは固定・本体の方位では回さない）。"""
    dt_local = datetime.fromisoformat(args.dt) if args.dt else _now_local()
    sky = compute_sky_hdmi(dt_local, args.tz, args.lat, args.lon, cat=cat, lines=lines,
                           dsos=dsos, dso_names=dso_names, cnames=cnames,
                           mag_view=args.hdmi_mag)
    bodies = _get_bodies(args, bcache, dt_local)
    return build_hdmi_scene(dt_local, args.tz, args.lat, args.lon, sky=sky, bodies=bodies,
                            w=size[0], h=size[1], mirror_ew=args.mirror_ew,
                            heading=args.hdmi_heading, mag_view=args.hdmi_mag)


def _apply_nav(state, ev, n, m):
    """キーボードのナビ操作イベント ev で状態機械を遷移させる（エンコーダと並行）。

    enter=深く / tab=惑星リスト / up,down=カーソルor拡縮 / esc=一段戻る。
    """
    mode = state["mode"]
    if ev == "enter":
        if mode == "MAP":
            state["mode"] = "LIST"
        elif mode == "LIST" and n:
            state["selected"] = state["cursor"]
            state["czoom"] = 1.0
            state["zrot"] = 0
            state["mode"] = "ZOOM"
        elif mode == "PLIST" and m:
            state["pselected"] = state["pcursor"]
            state["pzoom"] = 1.0
            state["pzrot"] = 0
            state["mode"] = "PZOOM"
    elif ev == "tab":
        # 2 つのリストを切替（MAP/星座リスト→惑星リスト、惑星リスト→星座リスト）。
        if mode in ("MAP", "LIST"):
            state["mode"] = "PLIST"
        elif mode == "PLIST":
            state["mode"] = "LIST"
    elif ev in ("up", "down"):
        d = -1 if ev == "up" else 1
        if mode == "LIST" and n:
            state["cursor"] = (state["cursor"] + d) % n
        elif mode == "PLIST" and m:
            state["pcursor"] = (state["pcursor"] + d) % m
        elif mode == "ZOOM":
            f = 1.15 if ev == "up" else 1.0 / 1.15
            state["czoom"] = min(8.0, max(0.3, state["czoom"] * f))
        elif mode == "PZOOM":
            f = 1.15 if ev == "up" else 1.0 / 1.15
            state["pzoom"] = min(8.0, max(0.3, state["pzoom"] * f))
    elif ev == "esc":
        state["mode"] = {"ZOOM": "LIST", "LIST": "MAP",
                         "PZOOM": "PLIST", "PLIST": "MAP"}.get(mode, mode)


def build_frame(args, cat, lines, dsos, cnames, groups, bstars, hsrc, bcache, scache,
                state, nav=None, enc=None):
    """Chain Encoder 入力で 5 モード遷移し、モードに応じた Scene を返す。

    星座（赤起点）: MAP --赤--> LIST（赤回転=カーソル/青=選択→ZOOM/赤=MAP）、ZOOM --青--> LIST。
    惑星（青起点・逆操作）: MAP --青--> PLIST（青回転=カーソル/赤=選択→PZOOM/青=MAP）、PZOOM --赤--> PLIST。
    """
    if enc is None and hsrc is not None and hasattr(hsrc, "drain_input"):
        enc = hsrc                      # 互換: CoreS3 方位ソースが同じポートでエンコーダも読む
    inp = enc.drain_input() if enc is not None else _NO_INPUT
    dt_local = datetime.fromisoformat(args.dt) if args.dt else _now_local()
    n = len(groups)
    # 惑星/月 ＋ 1 等星（現在の alt/az を毎フレーム計算）を 1 つのリストに。
    blist = _bodies_list(_get_bodies(args, bcache, dt_local))
    if bstars:
        lst = _lst_now(args, dt_local)
        for bs in bstars:
            alt, az = radec_to_altaz(bs["ra"], bs["dec"], args.lat, lst)
            blist.append({"name": bs["name"], "alt": alt, "az": az, "mag": bs["mag"],
                          "kind": "star", "hip": bs["hip"], "group": bs["group"]})
    m = len(blist)
    sens = max(1, int(args.enc_sensitivity))

    # キーボード（stdin）ナビ＝エンコーダと並行に状態機械を動かす（CZ 単体対応）。
    if nav is not None:
        for ev in nav.drain():
            _apply_nav(state, ev, n, m)

    mode = state["mode"]
    if mode == "MAP":
        if inp["red_press"]:
            state["mode"] = "LIST"
        elif inp["blue_press"]:
            state["mode"] = "PLIST"
    elif mode == "LIST":
        if n:
            state["rot"] += inp["red_rot"]
            steps = int(state["rot"] / sens)
            if steps:
                state["cursor"] = (state["cursor"] + steps) % n
                state["rot"] -= steps * sens
        if inp["blue_press"] and n:
            state["selected"] = state["cursor"]
            state["czoom"] = 1.0            # 拡縮倍率リセット（画面フィットから）
            state["zrot"] = 0
            state["mode"] = "ZOOM"
        elif inp["red_press"]:
            state["mode"] = "MAP"
    elif mode == "ZOOM":
        # 青回転で拡大/縮小（目印星も同倍率）。青押下でリストへ戻る。
        state["zrot"] += inp["blue_rot"]
        zsteps = int(state["zrot"] / sens)
        if zsteps:
            state["czoom"] = min(8.0, max(0.3, state["czoom"] * (1.15 ** zsteps)))
            state["zrot"] -= zsteps * sens
        if inp["blue_press"]:
            state["mode"] = "LIST"
    elif mode == "PLIST":
        if m:
            state["prot"] += inp["blue_rot"]
            steps = int(state["prot"] / sens)
            if steps:
                state["pcursor"] = (state["pcursor"] + steps) % m
                state["prot"] -= steps * sens
        if inp["red_press"] and m:
            state["pselected"] = state["pcursor"]
            state["pzoom"] = 1.0            # 拡縮倍率リセット
            state["pzrot"] = 0
            state["mode"] = "PZOOM"
        elif inp["blue_press"]:
            state["mode"] = "MAP"
    elif mode == "PZOOM":
        # 赤回転で拡大/縮小（目印星も同倍率）。赤押下でリストへ戻る。
        state["pzrot"] += inp["red_rot"]
        psteps = int(state["pzrot"] / sens)
        if psteps:
            state["pzoom"] = min(8.0, max(0.3, state["pzoom"] * (1.15 ** psteps)))
            state["pzrot"] -= psteps * sens
        if inp["red_press"]:
            state["mode"] = "PLIST"

    mode = state["mode"]
    if nav is not None and nav.hdmi is not None:
        # HDMI 出力中、拡大表示は HDMI に出る。モニタは本体の向きと関係ないので、HDMI の全天図と
        # 同じ固定の向きにする（方位の細かな揺れで星がぶれるのを防ぐ）
        heading = args.hdmi_heading
    else:
        heading = hsrc.heading() if hsrc is not None else None
        heading = heading if heading is not None else 0.0
    if mode == "LIST":
        return build_list_scene(groups, state["cursor"], dt_local, args.tz,
                                args.lat, args.lon)
    if mode == "ZOOM" and n:
        return build_zoom_scene(groups[state["selected"]], cat, dt_local, args.tz,
                                args.lat, args.lon, heading=heading,
                                mirror_ew=args.mirror_ew, zoom_mult=state["czoom"])
    if mode == "PLIST":
        return build_plist_scene(blist, state["pcursor"], dt_local, args.tz,
                                 args.lat, args.lon)
    if mode == "PZOOM" and m:
        entry = blist[state["pselected"] % m]
        return build_pzoom_scene(entry, cat, dt_local, args.tz, args.lat, args.lon,
                                 heading=heading, mirror_ew=args.mirror_ew,
                                 zoom=6.0 * state["pzoom"], group=entry.get("group"))
    return build_once(args, cat, lines, dsos, hsrc, bcache, scache, cnames)


def make_heading_source(args):
    """--mag-port / --heading から方位ソースを組む（無ければ None）。"""
    from heading_source import CoreS3HeadingSource, FixedHeadingSource, IioHeadingSource
    src = getattr(args, "mag_source", None)
    if src == "iio":                      # CardputerZero 内蔵 BMM150＋BMI270（Linux IIO）
        return IioHeadingSource(alpha=args.heading_alpha,
                                declination=args.declination,
                                zero_offset=args.heading_offset,
                                invert=args.heading_invert,
                                use_tilt=not args.no_tilt,
                                offset_x=args.mag_offset_x,
                                offset_y=args.mag_offset_y,
                                offset_z=args.mag_offset_z,
                                span_x=args.mag_span_x,
                                span_y=args.mag_span_y,
                                span_z=args.mag_span_z,
                                ell_offset=getattr(args, "mag_ellipsoid_offset", None),
                                ell_matrix=getattr(args, "mag_ellipsoid_matrix", None),
                                accel_gate=args.accel_gate,
                                mag_signs=getattr(args, "iio_mag_signs", None),
                                acc_signs=getattr(args, "iio_acc_signs", None))
    if src == "none":
        return FixedHeadingSource(args.heading) if args.heading is not None else None
    if args.mag_port is not None:
        port = args.mag_port or None      # 空文字なら OS 既定ポート
        return CoreS3HeadingSource(port, alpha=args.heading_alpha,
                                   declination=args.declination,
                                   zero_offset=args.heading_offset,
                                   invert=args.heading_invert,
                                   use_tilt=not args.no_tilt,
                                   offset_x=args.mag_offset_x,
                                   offset_y=args.mag_offset_y,
                                   offset_z=args.mag_offset_z,
                                   span_x=args.mag_span_x,
                                   span_y=args.mag_span_y,
                                   span_z=args.mag_span_z,
                                   ell_offset=getattr(args, "mag_ellipsoid_offset", None),
                                   ell_matrix=getattr(args, "mag_ellipsoid_matrix", None),
                                   accel_gate=args.accel_gate)
    if args.heading is not None:
        return FixedHeadingSource(args.heading + args.heading_offset + args.declination)
    return None


def make_encoder_input(args, hsrc):
    """Chain Encoder の入力源を組む（無ければ None＝キーボードのみ）。

    方位ソースが CoreS3（--mag-port）なら同じポートを読んでいるのでそれを使う（1 ポート 1 リーダ）。
    それ以外は shared/input_encoder の CoreS3EncoderInput を単独で動かす（方位は内蔵 BMM150 のまま、
    操作だけ CoreS3 のエンコーダ）。CoreS3 が無ければ入力が来ないだけで、抜き差しにも追従する。
      enc_source: auto=Linux では /dev/ttyACM* を探す（Windows は enc_port 指定時のみ）
                  cores3=必ず使う / off=使わない
    """
    src = getattr(args, "enc_source", None) or "auto"
    if src == "off":
        return None
    if hsrc is not None and hasattr(hsrc, "drain_input"):
        return hsrc
    port = getattr(args, "enc_port", None) or None
    if port is None and sys.platform.startswith("win"):
        if src != "cores3":
            return None
        port = "COM5"
    try:
        from shared.input_encoder import CoreS3EncoderInput
    except Exception as ex:  # noqa: BLE001
        print(f"# encoder input unavailable: {ex}", file=sys.stderr)
        return None
    print(f"# encoder input: cores3 ({port or '/dev/ttyACM*'})", file=sys.stderr)
    return CoreS3EncoderInput(port=port).start()


def _enc_meta(enc) -> dict:
    """Scene の meta に載せるエンコーダの状態（UI・診断用）。"""
    if enc is None:
        return {"state": "off"}
    # CoreS3 方位ソースは enc_status()、単独の CoreS3EncoderInput は status()
    fn = getattr(enc, "enc_status", None) or getattr(enc, "status", None)
    return fn() if fn is not None else {"state": "?"}


def build_parser() -> argparse.ArgumentParser:
    """サイドカーの引数定義（テストからも既定値を使えるよう main から分けている）。"""
    ap = argparse.ArgumentParser(description="App16 星座盤 サイドカー (Scene JSON)")
    ap.add_argument("--data", default=os.path.join(_APP, "data"),
                    help="stars.bin 等のあるディレクトリ")
    ap.add_argument("--lat", type=float, default=None,
                    help="観測地の緯度。未指定なら 前回の GNSS 測位 → 既定（札幌 43.06）の順")
    ap.add_argument("--lon", type=float, default=None,
                    help="観測地の経度。未指定なら 前回の GNSS 測位 → 既定（札幌 141.35）の順")
    ap.add_argument("--gnss", choices=["auto", "grove", "off"], default="auto",
                    help="GNSS から位置と時刻を取る。auto=Cap LoRa-1262（CardputerZero でのみ試す）／"
                         "grove=Grove ポートの GPS ユニット／off=使わない")
    ap.add_argument("--dt", default=None, help="ローカル日時 ISO（未指定なら現在時刻）")
    ap.add_argument("--tz", type=float, default=9.0)
    ap.add_argument("--mag-view", type=float, default=4.5)
    ap.add_argument("--mirror-ew", action="store_true")
    ap.add_argument("--no-planets", action="store_true")
    ap.add_argument("--ephem", choices=["auto", "lite", "skyfield"], default="auto",
                    help="惑星・月の計算: lite=軽量(依存なし) / skyfield=高精度 / "
                         "auto=Skyfield と DE421 が揃っていれば skyfield、無ければ lite")
    ap.add_argument("--bodies-interval", type=float, default=10.0,
                    help="惑星・月の再計算間隔[秒]（Skyfield は重いので低頻度キャッシュ）")
    ap.add_argument("--sky-interval", type=float, default=10.0,
                    help="恒星・星座線・DSO の alt/az 再計算間隔[秒]（heading 回転を軽くする）")
    ap.add_argument("--interval", type=float, default=0.0,
                    help="秒。>0 でこの間隔でフレームを繰り返し出力（JSON Lines）")
    # 方式A: 自機の向きを画面上に固定する方位入力。
    ap.add_argument("--heading", type=float, default=None,
                    help="固定方位[deg]で回転（北=0・東回り）。--mag-port 未指定時に有効")
    ap.add_argument("--mag-port", nargs="?", const="", default=None,
                    help="CoreS3 BMM150 をライブ読取して回転。値省略で OS 既定ポート")
    ap.add_argument("--mag-source", choices=["cores3", "iio", "none"], default=None,
                    help="方位ソース: iio=CardputerZero 内蔵 BMM150(Linux IIO) / cores3=CoreS3(USB) / "
                         "未指定は --mag-port があれば cores3")
    ap.add_argument("--iio-mag-signs", default=None, help="IIO 磁気の軸符号 例 1,-1,1")
    ap.add_argument("--iio-acc-signs", default=None, help="IIO 加速度の軸符号 例 1,1,-1")
    ap.add_argument("--declination", type=float, default=0.0,
                    help="磁気偏角[deg]（磁北→真北。西偏はマイナス。例 札幌 -9）")
    ap.add_argument("--heading-offset", type=float, default=0.0,
                    help="センサ取付角オフセット[deg]")
    ap.add_argument("--heading-alpha", type=float, default=0.2,
                    help="方位 EMA 係数（大きいほど追従速・雑音増）")
    ap.add_argument("--heading-invert", action="store_true",
                    help="方位の回転向きを反転")
    ap.add_argument("--no-tilt", action="store_true",
                    help="傾き補正を無効化（加速度があっても水平前提で heading を出す）")
    ap.add_argument("--accel-gate", type=float, default=0.12,
                    help="動作中(|a|が1gからこの幅[g]超で外れる)は heading 更新を止める。0で無効")
    ap.add_argument("--enc-sensitivity", type=float, default=2.0,
                    help="星座リストのカーソル移動感度（この回転カウントで1行進む）")
    ap.add_argument("--enc-source", choices=["auto", "cores3", "off"], default="auto",
                    help="Chain Encoder の入力: auto=CoreS3 が USB にあれば使う（Linux）／"
                         "cores3=必ず CoreS3 を探す／off=使わない（キーボードのみ）")
    ap.add_argument("--enc-port", default=None,
                    help="エンコーダ用 CoreS3 のシリアルポート（既定は /dev/ttyACM* を探す）")
    # ハード/ソフトアイアン較正（calib_probe.py の推定値。両 offset 指定で x/y 補正が有効）。
    ap.add_argument("--mag-offset-x", type=float, default=None, help="ハードアイアン中心 x")
    ap.add_argument("--mag-offset-y", type=float, default=None, help="ハードアイアン中心 y")
    ap.add_argument("--mag-span-x", type=float, default=1.0, help="360deg x 半スパン(soft-iron)")
    ap.add_argument("--mag-span-y", type=float, default=1.0, help="360deg y 半スパン(soft-iron)")
    ap.add_argument("--mag-offset-z", type=float, default=0.0, help="ハードアイアン中心 z（傾き補正用・3D較正）")
    ap.add_argument("--mag-span-z", type=float, default=None, help="3D z 半スパン（未指定は x/y 平均）")
    ap.add_argument("--hdmi", default=None, metavar="WxH",
                    help="HDMI 用の詳細 Scene を最初から出す（PC 確認用・例 1920x1080）。"
                         "実機では UI が HDMI の接続を検出して stdin で指示する")
    ap.add_argument("--hdmi-interval", type=float, default=30.0,
                    help="HDMI 用 Scene の再計算間隔[秒]（1 枚の描画に約 0.7 秒かかるため長め）")
    ap.add_argument("--hdmi-mag", type=float, default=5.5, help="HDMI 表示の限界等級")
    ap.add_argument("--hdmi-heading", type=float, default=180.0,
                    help="HDMI 表示で画面下に置く方位[deg]（既定 180＝南を向いて見上げた向き）")
    ap.add_argument("--config", default=_DEFAULT_CFG,
                    help=f"個体設定 JSON（既定 {_DEFAULT_CFG}）。CLI 引数がこれを上書き")
    return ap


def main() -> None:
    ap = build_parser()
    # 設定ファイルの値を argparse の既定に流し込む（＝CLI 未指定なら設定値、指定あれば CLI 優先）。
    cfg, cfg_path = _load_config(sys.argv)
    if cfg:
        ap.set_defaults(**cfg)
        print(f"# config loaded: {cfg_path} ({', '.join(sorted(cfg))})", file=sys.stderr)
    args = ap.parse_args()

    # カタログ類は一度だけロード（惑星・月は毎フレーム再計算）。
    cat = load_catalog(args.data)
    lines = load_constellation_lines(args.data)
    cnames = load_constellation_names(args.data, cat)
    groups = load_constellation_groups(args.data, cat)
    bstars = _bright_star_catalog(cat, groups)   # 1 等星（リストに追加・星座所属付き）
    dsos, dso_names, _m = load_dso(args.data)
    lcd_dsos = messier_only(dsos, dso_names)     # LCD は小さいので Messier 天体だけ（HDMI は全部）

    # 標準ランチャーは ESC 長押しでプロセスグループへ SIGTERM を送る。後始末（GNSS 用に
    # 入れた 5V 出力を戻す等）が必ず走るよう、SIGTERM／SIGHUP を通常終了に変換する。
    import signal

    def _terminate(*_):
        raise SystemExit(0)

    for _sig in (signal.SIGTERM, getattr(signal, "SIGHUP", signal.SIGTERM)):
        signal.signal(_sig, _terminate)

    loc = {"source": resolve_location(args)}
    gsrc = make_gnss(args)
    hsrc = make_heading_source(args)
    enc = make_encoder_input(args, hsrc)
    bcache: dict = {"bodies": None, "t": None}   # 惑星・月の低頻度キャッシュ
    scache: dict = {"sky": None, "t": None}      # 恒星・星座線・DSO の alt/az キャッシュ
    state = {"mode": "MAP", "cursor": 0, "selected": 0, "rot": 0,   # 星座（赤）
             "czoom": 1.0, "zrot": 0,                               # 星座拡大の拡縮
             "pcursor": 0, "pselected": 0, "prot": 0,               # 惑星/月（青）
             "pzoom": 1.0, "pzrot": 0}                              # 惑星拡大の拡縮
    nav = StdinNav()   # UI（キーボード）からの操作を stdin で受ける（CZ 単体対応）
    if args.hdmi:
        nav.hdmi = _parse_hdmi_cmd("hdmi on " + args.hdmi.lower().replace("x", " "))
    hcache: dict = {"t": None, "key": None}      # HDMI 用 Scene を最後に出した時刻と条件
    try:
        def one_frame():
            gmeta = apply_gnss(args, gsrc, loc, scache, bcache)
            frame = build_frame(args, cat, lines, lcd_dsos, cnames, groups, bstars,
                                hsrc, bcache, scache, state, nav, enc)
            frame.setdefault("meta", {})["gnss"] = gmeta
            frame["meta"]["enc"] = _enc_meta(enc)
            out = json.dumps(frame, separators=(",", ":")) + "\n"
            size = nav.hdmi
            if size is not None:
                key = (size, round(args.lat, 3), round(args.lon, 3))
                now = time.monotonic()
                if (hcache["key"] != key or hcache["t"] is None
                        or now - hcache["t"] >= args.hdmi_interval):
                    hframe = build_hdmi_frame(args, cat, lines, dsos, dso_names, cnames,
                                              bcache, size)
                    hframe["meta"]["gnss"] = gmeta
                    out += json.dumps(hframe, separators=(",", ":")) + "\n"
                    hcache["t"], hcache["key"] = now, key
            else:
                hcache["key"] = None              # 次に on になったら即座に出す
            return out

        if args.interval and args.interval > 0:
            while True:
                sys.stdout.write(one_frame())
                sys.stdout.flush()
                time.sleep(args.interval)
        else:
            sys.stdout.write(one_frame())
    finally:
        if enc is not None and enc is not hsrc:
            enc.close()
        if hsrc is not None:
            hsrc.close()
        if gsrc is not None:
            gsrc.close()          # 5V 出力を起動前の状態へ戻す


if __name__ == "__main__":
    main()
