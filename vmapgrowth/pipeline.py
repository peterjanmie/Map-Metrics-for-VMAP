"""Luồng chạy hằng ngày: sync → metrics → change feed."""
import datetime as dt
import logging
import shutil
import time
from pathlib import Path

import numpy as np

from . import engine, store, sync
from .config import env_token
from .regions import Regions, extract_communes, extract_provinces

LOG = logging.getLogger("vmapgrowth")


class Ctx:
    def __init__(self, cfg):
        self.cfg = cfg
        self.data = cfg.path(cfg["data_dir"])
        self._con = None
        self._regions = None
        self._communes = None

    @property
    def con(self):
        # mở kết nối khi cần, đóng (release) trong lúc tính toán lâu để dashboard vẫn đọc được DB
        if self._con is None:
            self._con = store.connect(self.cfg.path(self.cfg["db"]))
        return self._con

    def release(self):
        if self._con is not None:
            self._con.close()
            self._con = None

    @property
    def regions(self):
        if self._regions is None:
            gj = self.cfg.path(self.cfg["regions"]["provinces_geojson"])
            if not gj.exists():
                raise RuntimeError("Chưa có ranh giới tỉnh – chạy `init` trước")
            self._regions = Regions(gj)
        return self._regions

    @property
    def communes(self):
        """Xã/phường (nếu đã trích); None nếu chưa có file."""
        if self._communes is None:
            gj = self.cfg.path(self.cfg["regions"].get("communes_geojson", "data/regions/communes.geojson"))
            if not gj.exists():
                return None
            self._communes = Regions(gj, cell=0.01)
        return self._communes

    # ---------- snapshot ID way ----------
    def snap_path(self, source, date):
        return self.data / "snapshots" / f"{source}_{date:%Y%m%d}.npz"

    def latest_snapshot(self, source, before=None):
        files = sorted((self.data / "snapshots").glob(f"{source}_*.npz"))
        best = None
        for f in files:
            d = dt.datetime.strptime(f.stem.split("_")[1], "%Y%m%d").date()
            if before is None or d < before:
                best = (d, f)
        return best

    def save_snapshot(self, source, date, snap):
        np.savez_compressed(self.snap_path(source, date), **snap)
        keep = int(self.cfg["snapshots"]["keep"])
        files = sorted((self.data / "snapshots").glob(f"{source}_*.npz"))
        for f in files[:-keep]:
            f.unlink()


def init(ctx, force=False):
    gj = ctx.cfg.path(ctx.cfg["regions"]["provinces_geojson"])
    if force or not gj.exists():
        pbf = ctx.cfg.path(ctx.cfg["osm"]["pbf"])
        extract_provinces(pbf, gj, ctx.cfg["regions"]["country_poly_url"])
    cj = ctx.cfg.path(ctx.cfg["regions"].get("communes_geojson", "data/regions/communes.geojson"))
    if force or not cj.exists():
        extract_communes(ctx.cfg.path(ctx.cfg["osm"]["pbf"]), gj, cj)
    r = ctx.regions
    store.save_regions(ctx.con, r.codes, r.names)
    if ctx.communes is not None:
        c = ctx.communes
        store.save_communes(ctx.con, c.codes, c.names, c.parents)
        LOG.info("Có %d xã/phường", len(c.codes))
    LOG.info("Có %d tỉnh: %s", len(r.codes), ", ".join(r.names))


def process_file(ctx, source, pbf, date, method="pbf"):
    t0 = time.time()
    prev = ctx.latest_snapshot(source, before=date)
    prev_ids = np.load(prev[1])["id"] if prev else None
    ctx.release()
    res = engine.compute(pbf, ctx.regions, prev_ids, ctx.communes)
    store.save_metrics(ctx.con, date, source, res.values, method)
    ctx.save_snapshot(source, date, res.snapshot)
    if source == "osm" and prev is not None:
        build_feed(ctx, date, res.new_ways)
    store.log_run(ctx.con, date, source, "metrics", "ok", time.time() - t0, res.stats)
    return res


def vmap_pbf_for(ctx):
    """File pbf VMAP mới nhất trên máy (để so khớp hình học), hoặc None."""
    v = ctx.cfg["vmap"]
    if not v.get("enabled"):
        return None
    if v["mode"] == "pbf_dir":
        files = sync.dated_pbfs(v["pbf_dir"], v.get("pbf_glob", "*.pbf"))
        return files[-1][1] if files else None
    p = ctx.cfg.path(v["pbf"])
    return p if p.exists() else None


def build_feed(ctx, date, new_ways):
    """Đường mới trên OSM (so với snapshot OSM hôm trước) mà VMAP chưa có – so khớp hình học."""
    from shapely.geometry import LineString
    from .conflate import coverage, status_of
    vpbf = vmap_pbf_for(ctx)
    ctx.release()
    covs = coverage(vpbf, new_ways) if (vpbf and new_ways) else [None] * len(new_ways)
    rows = []
    for w, cov in zip(new_ways, covs):
        status = status_of(cov) if vpbf else "new_in_osm"
        if status == "matched":
            continue
        wkt = LineString(w["coords"]).wkt if len(w.get("coords") or []) >= 2 else None
        rows.append((date, w["way_id"], w["highway"], w["name"], w["length_km"], w["lon"], w["lat"],
                     w.get("region", ""), status, cov, wkt))
    con = ctx.con
    con.execute("DELETE FROM change_feed WHERE date=?", [date])
    if rows:
        con.executemany("INSERT OR REPLACE INTO change_feed "
                        "(date, way_id, highway, name, length_km, lon, lat, region, status, coverage, geom_wkt) "
                        "VALUES (?,?,?,?,?,?,?,?,?,?,?)", rows)
    keep = int(ctx.cfg["feed"]["keep_days"])
    con.execute("DELETE FROM change_feed WHERE date < ?", [date - dt.timedelta(days=keep)])
    LOG.info("Change feed %s: %d/%d đường OSM mới cần xem (%s)", date, len(rows), len(new_ways),
             "so khớp hình học với VMAP" if vpbf else "chưa có VMAP")


# ---------------------------------------------------------------- OSM
def run_osm(ctx, max_days=60):
    pbf = ctx.cfg.path(ctx.cfg["osm"]["pbf"])
    url = ctx.cfg["osm"].get("replication_url") or None
    d = sync.file_date(pbf)
    if not store.has_metrics(ctx.con, d, "osm", "pbf"):
        process_file(ctx, "osm", pbf, d)
    for _ in range(max_days):
        t0 = time.time()
        ctx.release()
        try:
            d = sync.replication_step(pbf, url)
        except Exception as e:
            store.log_run(ctx.con, None, "osm", "sync", "error", time.time() - t0, e)
            raise
        if d is None:
            LOG.info("OSM đã mới nhất (%s)", sync.file_date(pbf))
            break
        store.log_run(ctx.con, d, "osm", "sync", "ok", time.time() - t0)
        process_file(ctx, "osm", pbf, d)


# ---------------------------------------------------------------- VMAP
def run_vmap(ctx, max_days=60):
    v = ctx.cfg["vmap"]
    if not v.get("enabled"):
        LOG.info("VMAP chưa bật trong config.yaml – bỏ qua")
        return
    mode = v["mode"]
    if mode == "pbf_dir":
        for d, p in sync.dated_pbfs(v["pbf_dir"], v.get("pbf_glob", "*.pbf")):
            if not store.has_metrics(ctx.con, d, "vmap", "pbf"):
                LOG.info("VMAP %s ← %s", d, p.name)
                process_file(ctx, "vmap", p, d)
        return
    pbf = ctx.cfg.path(v["pbf"])
    if not pbf.exists():
        raise RuntimeError(f"Thiếu file pbf nền VMAP: {pbf}")
    if mode == "replication":
        d = sync.file_date(pbf)
        if not store.has_metrics(ctx.con, d, "vmap", "pbf"):
            process_file(ctx, "vmap", pbf, d)
        for _ in range(max_days):
            d = sync.replication_step(pbf, v.get("replication_url") or None)
            if d is None:
                break
            process_file(ctx, "vmap", pbf, d)
        return
    if mode == "changesets":
        # con trỏ = thời điểm (UTC) mà file pbf trên máy đã phản ánh
        cursor = store.get_state(ctx.con, "vmap_cursor")
        if not cursor:
            base = v.get("base_timestamp") or (v.get("base_date") and v["base_date"] + "T23:59:59Z")
            if not base:
                h = sync.get_replication_header(str(pbf))
                base = h.timestamp.strftime("%Y-%m-%dT%H:%M:%SZ") if h.timestamp else None
            if not base:
                raise RuntimeError("Cần vmap.base_timestamp (thời điểm của file pbf nền) trong config.yaml")
            cursor = base
            # điểm tạm cho ngày của file nền; sẽ được ghi đè khi ngày đó khép lại
            process_file(ctx, "vmap", pbf, dt.datetime.fromisoformat(cursor.replace("Z", "+00:00")).date())
            store.set_state(ctx.con, "vmap_cursor", cursor)
        cur = dt.datetime.fromisoformat(cursor.replace("Z", "+00:00"))
        today = dt.datetime.now(dt.timezone.utc).date()
        token = env_token(ctx.cfg)
        day = cur.date()
        n = 0
        while day < today and n < max_days:
            t0 = time.time()
            cs = sync.list_changesets(v["api_base"], day, token, v.get("exclude_users") or ())
            cs = [c for c in cs if not c.get("closed_at") or
                  dt.datetime.fromisoformat(c["closed_at"].replace("Z", "+00:00")) > cur]
            cs.sort(key=lambda c: c.get("closed_at") or "")
            # changeset chỉ tải tạm để áp vào pbf rồi xoá ngay, không lưu lại trên máy
            osc_dir = ctx.data / "tmp" / "osc" / day.isoformat()
            try:
                files = sync.download_changesets(v["api_base"], cs, osc_dir, token)
                summ = sync.changes_summary(files) if files else {}
                ctx.release()
                sync.apply_osc_files(pbf, files, day.isoformat())
            finally:
                shutil.rmtree(osc_dir, ignore_errors=True)
            store.log_run(ctx.con, day, "vmap", "sync", "ok", time.time() - t0, f"{len(cs)} changeset {summ}")
            process_file(ctx, "vmap", pbf, day)
            cur = dt.datetime.combine(day + dt.timedelta(days=1), dt.time(), dt.timezone.utc)
            store.set_state(ctx.con, "vmap_cursor", cur.strftime("%Y-%m-%dT%H:%M:%SZ"))
            day += dt.timedelta(days=1)
            n += 1
        return
    raise RuntimeError(f"vmap.mode không hợp lệ: {mode}")


def run_backfill(ctx):
    from .backfill import resume
    resume(ctx, ctx.cfg)


def run_vmap_history(ctx):
    from .vmap_history import backfill_vmap, fill_pre_history
    if ctx.cfg["vmap"].get("enabled") and ctx.cfg["vmap"]["mode"] == "changesets":
        if store.get_state(ctx.con, "vmap_hist_complete") != "1":
            backfill_vmap(ctx)
        fill_pre_history(ctx)


def run_all(ctx):
    ok = True
    for name, fn in (("vmap", run_vmap), ("osm", run_osm), ("backfill", run_backfill), ("vmap_history", run_vmap_history)):
        try:
            fn(ctx)
        except Exception as e:  # noqa: BLE001
            ok = False
            LOG.exception("Lỗi khi chạy %s: %s", name, e)
    return ok
