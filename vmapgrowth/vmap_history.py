"""Dựng lại lịch sử VMAP bằng cách HOÀN TÁC các changeset từ file pbf nền (lùi theo thời gian).

Ý tưởng: trạng thái VMAP cuối ngày D = file nền trừ đi mọi thay đổi do changeset đóng SAU ngày D.
Với mỗi đối tượng bị đụng tới sau D, lấy thay đổi có phiên bản NHỎ NHẤT e:
  - e là tạo mới        → đối tượng chưa tồn tại ở D → xoá
  - e là sửa/xoá (ver v) → khôi phục phiên bản v-1 (lấy qua API, gộp nhiều đối tượng một lần)
Các thao tác này ghi thành một file osc (phiên bản cao giả để chắc chắn ghi đè) rồi áp vào bản sao file nền.
"""
import datetime as dt
import logging
import os
import re
import time
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import osmium
import requests

from . import engine, store, sync
from .config import env_token

LOG = logging.getLogger("vmapgrowth")
HIGH = 2_000_000_000          # phiên bản giả, lớn hơn mọi phiên bản thật (int32)
BATCH = 150                   # số đối tượng mỗi lần gọi /nodes?nodes=1v2,...
WORKERS = 4
TYPES = ("node", "way", "relation")


def _z(t):
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_ts(s):
    return dt.datetime.fromisoformat(s.replace("Z", "+00:00"))


# ---------------------------------------------------------------- 1. changeset
def collect_changesets(api, start_day, end_ts, token, exclude):
    """Danh sách changeset ĐÓNG trong [start_day, end_ts]."""
    out = {}
    day = start_day
    while day <= end_ts.date():
        for c in sync.list_changesets(api, day, token, exclude):
            ca = c.get("closed_at")
            if ca and _parse_ts(ca) <= end_ts:
                out[c["id"]] = c
        day += dt.timedelta(days=1)
    return sorted(out.values(), key=lambda c: c["closed_at"])


def _download_one(args):
    api, token, c, folder = args
    f = folder / f"{c['id']}.osc"
    if f.exists() and f.stat().st_size > 0:
        return f
    s = sync._session(token)
    for attempt in range(5):
        try:
            r = s.get(f"{api}/changeset/{c['id']}/download", timeout=300)
            r.raise_for_status()
            f.write_bytes(r.content)
            return f
        except requests.RequestException:
            time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"Không tải được changeset {c['id']}")


def download_all(api, token, changesets, folder):
    folder.mkdir(parents=True, exist_ok=True)
    with ThreadPoolExecutor(WORKERS) as ex:
        files = list(ex.map(_download_one, [(api, token, c, folder) for c in changesets]))
    return files


def read_entries(changesets, files):
    """[(closed_at, action, type, id, version)]"""
    out = []
    for c, f in zip(changesets, files):
        try:
            tree = ET.parse(f)
        except ET.ParseError:
            LOG.warning("Bỏ qua changeset hỏng %s", c["id"])
            continue
        for act in tree.getroot():
            if act.tag not in ("create", "modify", "delete"):
                continue
            for e in act:
                if e.tag in TYPES and e.get("version"):
                    out.append((c["closed_at"], act.tag, e.tag, int(e.get("id")), int(e.get("version"))))
    return out


# ---------------------------------------------------------------- 2. phiên bản cũ
def _fetch_batch(s, api, typ, keys, out):
    """keys: [(id, version)]. Gặp lỗi thì chia đôi tới khi cô lập được đối tượng không lấy được."""
    q = ",".join(f"{i}v{v}" for i, v in keys)
    for attempt in range(3):
        try:
            r = s.get(f"{api}/{typ}s", params={typ + "s": q}, timeout=120)
            break
        except requests.RequestException:
            time.sleep(2 * (attempt + 1))
    else:
        r = None
    if r is not None and r.status_code == 200:
        got = set()
        for e in ET.fromstring(r.content).findall(typ):
            k = (int(e.get("id")), int(e.get("version")))
            got.add(k)
            if e.get("visible", "true") == "true":
                out[(typ, *k)] = ET.tostring(e, encoding="unicode")
            else:
                out[(typ, *k)] = None
        for k in keys:
            if k not in got:
                out[(typ, *k)] = None
        return
    if len(keys) == 1:
        out[(typ, *keys[0])] = None            # không lấy được → coi như không tồn tại ở phiên bản đó
        return
    mid = len(keys) // 2
    _fetch_batch(s, api, typ, keys[:mid], out)
    _fetch_batch(s, api, typ, keys[mid:], out)


def fetch_old_versions(api, token, need, cache_file):
    """need: set (type,id,version). Trả dict (type,id,version) → xml hoặc None. Có cache trên đĩa."""
    import pickle
    cache = {}
    if cache_file.exists():
        cache = pickle.loads(cache_file.read_bytes())
    todo = sorted(k for k in need if k not in cache)
    LOG.info("Phiên bản cũ: cần %d, đã có cache %d, phải tải %d", len(need), len(need) - len(todo), len(todo))
    chunks = []
    for typ in TYPES:
        ks = [(i, v) for t, i, v in todo if t == typ]
        chunks += [(typ, ks[i:i + BATCH]) for i in range(0, len(ks), BATCH)]

    def work(ch):
        s = sync._session(token)
        res = {}
        _fetch_batch(s, api, ch[0], ch[1], res)
        return res

    done = 0
    with ThreadPoolExecutor(WORKERS) as ex:
        for res in ex.map(work, chunks):
            cache.update(res)
            done += 1
            if done % 20 == 0 or done == len(chunks):
                LOG.info("  tải phiên bản cũ %d/%d lô", done, len(chunks))
                cache_file.write_bytes(pickle.dumps(cache))
    if chunks:
        cache_file.write_bytes(pickle.dumps(cache))
    return cache


# ---------------------------------------------------------------- 3. osc hoàn tác + áp dụng
def write_undo_osc(path, best, old):
    mods, dels = [], []
    for (typ, eid), (action, ver) in best.items():
        if action == "create":
            dels.append((typ, eid))
            continue
        xml = old.get((typ, eid, ver - 1))
        if xml is None:
            dels.append((typ, eid))
        else:
            mods.append(re.sub(r'version="\d+"', f'version="{HIGH}"', xml, count=1))
    with open(path, "w", encoding="utf-8") as f:
        f.write('<?xml version="1.0" encoding="UTF-8"?>\n<osmChange version="0.6" generator="vmapgrowth">\n<modify>\n')
        f.write("\n".join(mods))
        f.write('\n</modify>\n<delete>\n')
        for typ, eid in dels:
            extra = ' lat="0" lon="0"' if typ == "node" else ""
            f.write(f'<{typ} id="{eid}" version="{HIGH}" visible="false" timestamp="2026-01-01T00:00:00Z" '
                    f'changeset="0"{extra}/>\n')
        f.write("</delete>\n</osmChange>\n")
    return len(mods), len(dels)


def apply_to_copy(base, osc, dest):
    mr = osmium.MergeInputReader()
    mr.add_file(str(osc))
    h = osmium.io.Header()
    h.set("generator", "vmapgrowth")
    if os.path.exists(dest):
        os.unlink(dest)
    w = osmium.io.Writer(str(dest), h, True)
    try:
        mr.apply_to_reader(osmium.io.Reader(str(base)), w, with_history=False)
    finally:
        w.close()


# ---------------------------------------------------------------- 4. điều phối
def backfill_vmap(ctx, max_days=None):
    v = ctx.cfg["vmap"]
    api = v["api_base"]
    token = env_token(ctx.cfg)
    base = ctx.data / "vmap" / "base_snapshot.osm.pbf"
    if not base.exists():
        raise RuntimeError(f"Thiếu {base} (bản sao bất biến của file nền VMAP)")
    base_ts = _parse_ts(v["base_timestamp"])
    start_day = dt.date.fromisoformat(v.get("history_start", "2026-11-05"))
    work = ctx.data / "vmap" / "hist"
    work.mkdir(parents=True, exist_ok=True)

    days = []                                    # các ngày cần dựng: [start_day-1 .. ngày-trước-ngày-nền]
    d = start_day - dt.timedelta(days=1)
    while d < base_ts.date():
        days.append(d)
        d += dt.timedelta(days=1)
    def _done(d):
        return store.has_metrics(ctx.con, d, "vmap", "pbf") and (
            ctx.communes is None or store.has_commune_rows(ctx.con, d, "vmap"))
    todo = [d for d in days if not _done(d)]
    if not todo:
        LOG.info("Lịch sử VMAP đã đủ")
        store.set_state(ctx.con, "vmap_hist_complete", "1")
        return
    ctx.release()

    t0 = time.time()
    cs = collect_changesets(api, start_day, base_ts, token, v.get("exclude_users") or ())
    LOG.info("Có %d changeset từ %s đến %s", len(cs), start_day, _z(base_ts))
    files = download_all(api, token, cs, work / "osc")
    entries = read_entries(cs, files)
    LOG.info("Đọc %d thay đổi đối tượng (%.0fs)", len(entries), time.time() - t0)
    need = {(t, i, ver - 1) for (_, a, t, i, ver) in entries if a in ("modify", "delete") and ver > 1}
    old = fetch_old_versions(api, token, need, work / "old_versions.pkl")

    entries.sort(key=lambda e: e[0])
    best, k = {}, len(entries)                   # best[(type,id)] = (action, version nhỏ nhất) của thay đổi sau mốc
    n_done = 0
    for D in sorted(days, reverse=True):
        cutoff = _z(dt.datetime.combine(D + dt.timedelta(days=1), dt.time(), dt.timezone.utc))
        while k > 0 and entries[k - 1][0] >= cutoff:
            k -= 1
            _, act, typ, eid, ver = entries[k]
            cur = best.get((typ, eid))
            if cur is None or ver < cur[1]:
                best[(typ, eid)] = (act, ver)
        if D not in todo:
            continue
        if max_days is not None and n_done >= max_days:
            break
        t1 = time.time()
        osc = work / f"undo_{D}.osc"
        nm, nd = write_undo_osc(osc, best, old)
        tmp = work / f"vmap_{D}.osm.pbf"
        apply_to_copy(base, osc, tmp)
        t2 = time.time()
        res = engine.compute(tmp, ctx.regions, None, ctx.communes)
        store.save_metrics(ctx.con, D, "vmap", res.values, "pbf")
        store.log_run(ctx.con, D, "vmap", "history", "ok", time.time() - t1,
                      f"hoàn tác {len(best)} đối tượng (khôi phục {nm}, xoá {nd})")
        ctx.release()
        tmp.unlink(missing_ok=True)
        osc.unlink(missing_ok=True)
        n_done += 1
        LOG.info("VMAP %s xong: undo %d đối tượng, áp %.0fs, tính %.0fs", D, len(best), t2 - t1, time.time() - t2)
    if all(_done(d) for d in days):
        store.set_state(ctx.con, "vmap_hist_complete", "1")
    ctx.release()


def fill_pre_history(ctx):
    """Trước mốc dựng lại được, VMAP còn đồng bộ từ OSM → coi VMAP = OSM (method='osm_synced')."""
    v = ctx.cfg["vmap"]
    if not v.get("assume_osm_before_history", True):
        return
    start = dt.date.fromisoformat(v.get("history_start", "2026-11-05")) - dt.timedelta(days=1)
    con = ctx.con
    con.execute("DELETE FROM metrics_daily WHERE source='vmap' AND method='osm_synced'")
    con.execute("""INSERT OR REPLACE INTO metrics_daily
                   SELECT date, 'vmap', region, metric, value, 'osm_synced' FROM metrics_daily
                   WHERE source='osm' AND date < ?""", [start])
