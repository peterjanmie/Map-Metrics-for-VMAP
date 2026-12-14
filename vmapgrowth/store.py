"""Lưu trữ DuckDB."""
import datetime as dt
import time

import duckdb

SCHEMA = """
CREATE TABLE IF NOT EXISTS metrics_daily(
  date DATE, source VARCHAR, region VARCHAR, metric VARCHAR, value DOUBLE, method VARCHAR,
  PRIMARY KEY(date, source, region, metric));
CREATE TABLE IF NOT EXISTS regions(code VARCHAR PRIMARY KEY, name VARCHAR);
CREATE TABLE IF NOT EXISTS communes(code VARCHAR PRIMARY KEY, name VARCHAR, province VARCHAR);
CREATE TABLE IF NOT EXISTS change_feed(
  date DATE, way_id BIGINT, highway VARCHAR, name VARCHAR, length_km DOUBLE,
  lon DOUBLE, lat DOUBLE, region VARCHAR, status VARCHAR, PRIMARY KEY(date, way_id));
CREATE TABLE IF NOT EXISTS runs(
  ts TIMESTAMP, date DATE, source VARCHAR, step VARCHAR, status VARCHAR, seconds DOUBLE, message VARCHAR);
CREATE TABLE IF NOT EXISTS state(key VARCHAR PRIMARY KEY, value VARCHAR);
ALTER TABLE change_feed ADD COLUMN IF NOT EXISTS coverage DOUBLE;
ALTER TABLE change_feed ADD COLUMN IF NOT EXISTS geom_wkt VARCHAR;
"""


def connect(path, read_only=False, retries=20):
    for i in range(retries):
        try:
            con = duckdb.connect(str(path), read_only=read_only)
            if not read_only:
                con.execute(SCHEMA)
            return con
        except duckdb.IOException:
            if i == retries - 1:
                raise
            time.sleep(0.5)


def save_metrics(con, date, source, values, method):
    rows = [(date, source, r, m, v, method) for (r, m), v in values.items()]
    con.execute("BEGIN")
    if method != "ohsome":
        # số liệu tính trực tiếp từ pbf thay thế mọi số liệu backfill cùng ngày
        con.execute("DELETE FROM metrics_daily WHERE date=? AND source=?", [date, source])
    con.executemany("INSERT OR REPLACE INTO metrics_daily VALUES (?,?,?,?,?,?)", rows)
    con.execute("COMMIT")


def has_metrics(con, date, source, method=None):
    q = "SELECT count(*) FROM metrics_daily WHERE date=? AND source=?"
    args = [date, source]
    if method:
        q += " AND method=?"
        args.append(method)
    return con.execute(q, args).fetchone()[0] > 0


def save_regions(con, codes, names):
    con.execute("DELETE FROM regions")
    con.executemany("INSERT INTO regions VALUES (?,?)", list(zip(codes, names)))


def save_communes(con, codes, names, parents):
    con.execute("DELETE FROM communes")
    con.executemany("INSERT INTO communes VALUES (?,?,?)", list(zip(codes, names, parents)))


def has_commune_rows(con, date, source):
    return con.execute("SELECT count(*) FROM metrics_daily WHERE date=? AND source=? AND region LIKE 'C%' "
                       "AND region NOT LIKE 'VN%'", [date, source]).fetchone()[0] > 0


def log_run(con, date, source, step, status, seconds, message=""):
    con.execute("INSERT INTO runs VALUES (?,?,?,?,?,?,?)",
                [dt.datetime.now(), date, source, step, status, round(seconds, 1), str(message)[:2000]])


def get_state(con, key, default=None):
    r = con.execute("SELECT value FROM state WHERE key=?", [key]).fetchone()
    return r[0] if r else default


def set_state(con, key, value):
    con.execute("INSERT OR REPLACE INTO state VALUES (?,?)", [key, str(value)])
