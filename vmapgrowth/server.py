"""Server nội bộ (localhost): API JSON đọc DuckDB + trang dashboard."""
import csv
import io
import json
import logging
import mimetypes
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import store
from .config import ROOT
from .metrics_def import METRICS

LOG = logging.getLogger("vmapgrowth")
WEB = ROOT / "web"
GRAN = {"day": "day", "week": "week", "month": "month", "quarter": "quarter"}


def make_handler(cfg):
    db = cfg.path(cfg["db"])

    def q(sql, args=()):
        con = store.connect(db, read_only=True)
        try:
            cur = con.execute(sql, list(args))
            cols = [c[0] for c in cur.description]
            return [dict(zip(cols, r)) for r in cur.fetchall()]
        finally:
            con.close()

    def series(p):
        metric = p.get("metric", "nav")
        region = p.get("region", "VN")
        gran = GRAN.get(p.get("gran", "week"), "week")
        d0 = p.get("from") if p.get("from") not in (None, "", "null") else "1900-01-01"
        d1 = p.get("to") if p.get("to") not in (None, "", "null") else "2999-12-31"
        sql = f"""
        WITH d AS (
          SELECT date, source, value FROM metrics_daily
          WHERE metric=? AND region=? AND date BETWEEN ? AND ?),
        p AS (
          SELECT {"date" if gran == "day" else f"date_trunc('{gran}', date)"} AS period, source,
                 arg_max(value, date) AS value, max(date) AS last_date
          FROM d GROUP BY 1, 2)
        SELECT strftime(max(last_date), '%Y-%m-%d') AS date,
               max(CASE WHEN source='vmap' THEN value END) AS vmap,
               max(CASE WHEN source='osm'  THEN value END) AS osm
        FROM p GROUP BY period ORDER BY period"""
        return q(sql, [metric, region, d0, d1])

    class H(BaseHTTPRequestHandler):
        def log_message(self, fmt, *a):
            LOG.debug(fmt, *a)

        def send(self, body, ctype="application/json; charset=utf-8", code=200, extra=None):
            if isinstance(body, (dict, list)):
                body = json.dumps(body, ensure_ascii=False, default=str)
            if isinstance(body, str):
                body = body.encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):  # noqa: N802
            u = urlparse(self.path)
            p = {k: v[0] for k, v in parse_qs(u.query).items()}
            try:
                if u.path == "/api/meta":
                    rng = q("SELECT source, strftime(min(date),'%Y-%m-%d') AS first, strftime(max(date),'%Y-%m-%d') AS last, "
                            "count(DISTINCT date) AS days FROM metrics_daily GROUP BY source")
                    runs = q("SELECT strftime(ts,'%Y-%m-%d %H:%M') AS ts, strftime(date,'%Y-%m-%d') AS date, source, step, status, seconds, message "
                             "FROM runs ORDER BY ts DESC LIMIT 15")
                    regions = q("SELECT code, name FROM regions ORDER BY name")
                    metrics = [dict(id=m["id"], name=m["name"], unit=m["unit"], desc=m["desc"], about=m["about"],
                                    how=m["how"], rules=m["rules"]) for m in METRICS]
                    try:
                        communes = q("SELECT code, name, province FROM communes ORDER BY province, name")
                    except Exception:  # noqa: BLE001
                        communes = []
                    return self.send(dict(metrics=metrics, regions=regions, communes=communes, sources=rng, runs=runs))
                if u.path == "/api/series":
                    return self.send(series(p))
                if u.path == "/api/feed":
                    days = int(p.get("days", 7))
                    rows = q("SELECT strftime(date,'%Y-%m-%d') AS date, way_id, highway, f.name, round(length_km,3) AS length_km, "
                             "lon, lat, r.name AS province, status, round(coverage,2) AS coverage "
                             "FROM change_feed f LEFT JOIN regions r ON r.code=f.region "
                             "WHERE date > (SELECT max(date) FROM change_feed) - ?::INT ORDER BY length_km DESC LIMIT 2000", [days])
                    return self.send(rows)
                if u.path == "/api/feed.geojson":
                    from shapely import wkt
                    from shapely.geometry import mapping
                    rows = q("SELECT * FROM change_feed WHERE date > (SELECT max(date) FROM change_feed) - 7")
                    fc = dict(type="FeatureCollection", features=[
                        dict(type="Feature",
                             geometry=mapping(wkt.loads(r["geom_wkt"])) if r.get("geom_wkt")
                             else dict(type="Point", coordinates=[r["lon"], r["lat"]]),
                             properties={k: (str(v) if k == "date" else v) for k, v in r.items()
                                         if k not in ("lon", "lat", "geom_wkt")})
                        for r in rows])
                    return self.send(fc, "application/geo+json",
                                     extra={"Content-Disposition": "attachment; filename=vmapgrowth_feed.geojson"})
                if u.path == "/api/download":
                    rows = series(p)
                    buf = io.StringIO()
                    w = csv.writer(buf)
                    w.writerow(["date", "region", "metric", "vmap", "osm"])
                    for r in rows:
                        w.writerow([r["date"], p.get("region", "VN"), p.get("metric", "nav"), r["vmap"], r["osm"]])
                    return self.send("﻿" + buf.getvalue(), "text/csv; charset=utf-8",
                                     extra={"Content-Disposition": f"attachment; filename=vmapgrowth_{p.get('metric','nav')}.csv"})
                # static
                path = "index.html" if u.path in ("", "/") else u.path.lstrip("/")
                f = (WEB / path).resolve()
                if WEB.resolve() in f.parents and f.is_file():
                    return self.send(f.read_bytes(), mimetypes.guess_type(str(f))[0] or "application/octet-stream")
                return self.send({"error": "not found"}, code=404)
            except Exception as e:  # noqa: BLE001
                LOG.exception("Lỗi API")
                return self.send({"error": str(e)}, code=500)

    return H


def serve(cfg):
    host, port = cfg["server"]["host"], int(cfg["server"]["port"])
    ThreadingHTTPServer.allow_reuse_address = False   # Windows: không cho 2 server chung cổng
    httpd = ThreadingHTTPServer((host, port), make_handler(cfg))
    LOG.info("Dashboard: http://%s:%d", host, port)
    httpd.serve_forever()
