"""Lấy lịch sử phía OSM qua ohsome API v2 (HeiGIT), không cần tải file lịch sử.

- Cần API key miễn phí: https://account.heigit.org/signup → biến môi trường OHSOME_API_KEY.
- v2 không còn groupBy/boundary → mỗi (metric, tỉnh) là 1 request. Giới hạn 15 request/phút và
  hạn mức theo ngày (~250 request) → tool lấy SỐ CẢ NƯỚC của mọi metric trước, rồi mới đến từng tỉnh;
  hết hạn mức thì dừng êm, lần chạy sau (hằng ngày) tự tiếp tục chỗ dừng.
- Ngày kết thúc được "ghim" ở lần chạy đầu để tiến độ không bị mất khi sang ngày mới.
- ohsome cắt hình học theo ranh giới tỉnh (clip=true), còn engine gán cả way vào tỉnh chứa điểm giữa
  → số theo tỉnh có thể lệch nhẹ ở chỗ nối hai phương pháp. Cột `method` ghi 'ohsome' hay 'pbf'.
"""
import datetime as dt
import json
import logging
import os
import time

import requests
import shapely
from shapely.geometry import mapping

from . import store
from .metrics_def import METRICS

LOG = logging.getLogger("vmapgrowth")
OHSOME = "https://api.heigit.org/ohsome-api/v2"
MIN_GAP = 4.2   # giây giữa 2 request (15 request / 60 s)


class QuotaExceeded(RuntimeError):
    pass


def get_key():
    key = os.environ.get("OHSOME_API_KEY")
    if key:
        return key
    if os.name == "nt":   # tác vụ Task Scheduler có thể không thừa hưởng biến môi trường mới đặt
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as k:
                return winreg.QueryValueEx(k, "OHSOME_API_KEY")[0]
        except OSError:
            return None
    return None


class Ohsome:
    def __init__(self, key):
        self.s = requests.Session()
        self.s.headers.update({"Authorization": key, "Content-Type": "application/json"})
        self.last = 0.0

    def _wait(self):
        gap = time.time() - self.last
        if gap < MIN_GAP:
            time.sleep(MIN_GAP - gap)
        self.last = time.time()

    def get(self, path):
        self._wait()
        r = self.s.get(f"{OHSOME}/{path}", timeout=60)
        r.raise_for_status()
        return r.json()

    def post(self, path, body, tries=6):
        for i in range(tries):
            self._wait()
            try:
                r = self.s.post(f"{OHSOME}/{path}", data=json.dumps(body), timeout=200)
            except requests.RequestException as e:
                LOG.warning("ohsome lỗi mạng: %s", e)
                time.sleep(15 * (i + 1))
                continue
            if r.status_code == 200:
                return r.json()
            if r.status_code == 403 and "uota" in r.text:
                raise QuotaExceeded("Hết hạn mức ohsome trong ngày – lần chạy sau sẽ tiếp tục chỗ dừng")
            if r.status_code in (401, 400, 403):
                raise RuntimeError(f"ohsome từ chối ({r.status_code}): {r.text[:400]}")
            LOG.warning("ohsome HTTP %s: %s – thử lại", r.status_code, r.text[:200])
            time.sleep(20 * (i + 1))
        raise RuntimeError(f"ohsome {path} thất bại sau {tries} lần")


def _latest(meta):
    try:
        return dt.datetime.fromisoformat(meta["temporalExtent"]["end"].replace("Z", "+00:00")).date()
    except (KeyError, ValueError, TypeError):
        return None


def _pinned_end(con, start, interval):
    """Ngày kết thúc đã ghim ở lần chạy đầu (kể cả lần chạy cũ ghi ngày trong khoá tiến độ)."""
    pin = store.get_state(con, f"ohsome_end:{start}_{interval}")
    if pin:
        return dt.date.fromisoformat(pin)
    row = con.execute("SELECT key FROM state WHERE key LIKE ? LIMIT 1", [f"ohsome:{start}\\_%:%"]).fetchone()
    if row:
        parts = row[0].split(":")[1].split("_")    # 'start_end_interval'
        if len(parts) == 3:
            return dt.date.fromisoformat(parts[1])
    return None


def backfill_osm(ctx, start, end=None, interval="P1W", metrics=None):
    key = get_key()
    if not key:
        raise RuntimeError("Thiếu OHSOME_API_KEY. Đăng ký miễn phí tại https://account.heigit.org/signup "
                           "rồi chạy: setx OHSOME_API_KEY <key>")
    con = ctx.con
    end = end or _pinned_end(con, start, interval)
    api = Ohsome(key)
    if end is None:
        end = _latest(api.get("metadata")) or (dt.date.today() - dt.timedelta(days=2))
    store.set_state(con, f"ohsome_end:{start}_{interval}", end.isoformat())
    tag = f"{start}_{end}_{interval}"

    regions = ctx.regions
    codes = list(regions.codes)
    aois = {c: mapping(g.simplify(0.002, preserve_topology=True)) for c, g in zip(codes, regions.geoms)}
    national = mapping(shapely.union_all(regions.geoms).simplify(0.004, preserve_topology=True))
    todo = [m for m in METRICS if not metrics or m["id"] in metrics]

    def done(m, code):
        return store.get_state(ctx.con, f"ohsome:{tag}:{m['id']}:{code}") == "done"

    tasks = []
    for m in todo:   # lượt 1: số cả nước, để màn hình mặc định đầy đủ sớm
        if not done(m, "VN") and not all(done(m, c) for c in codes):
            tasks.append((m, "VN"))
    for m in todo:   # lượt 2: từng tỉnh
        tasks += [(m, c) for c in codes if not done(m, c)]
    if not tasks:
        LOG.info("Backfill ohsome đã đầy đủ (%s)", tag)
        return
    LOG.info("Backfill OSM qua ohsome v2: %s → %s, bước %s – còn %d request", start, end, interval, len(tasks))

    t_start = time.time()
    n_done = 0
    for m, code in tasks:
        kind, flt = m["ohsome"]
        js = api.post(f"stats/features/{kind}.json", {
            "aoi": national if code == "VN" else aois[code], "filter": flt, "clip": True,
            "time": {"start": start.isoformat(), "end": end.isoformat(), "interval": interval}})
        res = js["result"]
        rows = []
        for ts, v in zip(res["timestamp"], res["value"]):
            d = dt.date.fromisoformat(ts[:10])
            rows.append((d, code, float(v or 0.0) / (1000.0 if kind == "length" else 1.0)))
        _save(ctx.con, m["id"], rows)
        store.set_state(ctx.con, f"ohsome:{tag}:{m['id']}:{code}", "done")
        if code != "VN" and all(done(m, c) for c in codes):
            _sum_national(ctx.con, m["id"])
            LOG.info("ohsome xong metric %s", m["id"])
        ctx.release()   # nhả khoá DB giữa các request để dashboard vẫn đọc được
        n_done += 1
        if n_done % 20 == 0:
            eta = (time.time() - t_start) / n_done * (len(tasks) - n_done) / 60
            LOG.info("ohsome %d/%d request (còn ~%.0f phút)", n_done, len(tasks), eta)
    store.log_run(ctx.con, None, "osm", "backfill", "ok", time.time() - t_start, f"{n_done} request, {tag}")


def resume(ctx, cfg):
    """Gọi từ lần chạy hằng ngày: tiếp tục backfill nếu bật; hết hạn mức thì dừng êm."""
    b = cfg.get("backfill") or {}
    if not b.get("enabled") or not get_key():
        return
    try:
        backfill_osm(ctx, dt.date.fromisoformat(str(b["start"])), None, b.get("interval", "P1W"))
    except QuotaExceeded as e:
        LOG.info("%s", e)
    except Exception as e:  # noqa: BLE001
        LOG.warning("Backfill ohsome lỗi (sẽ thử lại lần sau): %s", e)


def _save(con, metric, rows):
    """Ghi số liệu ohsome, không đè lên ngày đã có số liệu tính từ pbf."""
    have = {r[0] for r in con.execute(
        "SELECT DISTINCT date FROM metrics_daily WHERE source='osm' AND method='pbf'").fetchall()}
    data = [(d, "osm", code, metric, v, "ohsome") for d, code, v in rows if d not in have]
    if data:
        con.executemany("INSERT OR REPLACE INTO metrics_daily VALUES (?,?,?,?,?,?)", data)


def _sum_national(con, metric):
    con.execute("""
      INSERT OR REPLACE INTO metrics_daily
      SELECT date, 'osm', 'VN', metric, sum(value), 'ohsome' FROM metrics_daily
      WHERE source='osm' AND method='ohsome' AND metric=? AND region<>'VN'
        AND date NOT IN (SELECT DISTINCT date FROM metrics_daily WHERE source='osm' AND method='pbf')
      GROUP BY date, metric""", [metric])
