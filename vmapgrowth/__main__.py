"""python -m vmapgrowth <lệnh>

  init                 tạo DB, trích ranh giới tỉnh (lần đầu)
  run                  chạy hằng ngày: cập nhật VMAP + OSM bằng diff, tính metric, change feed
  metrics              tính metric cho một file pbf cụ thể (--source, --pbf, --date)
  backfill-osm         lấy lịch sử OSM qua ohsome API (--start, --end, --interval)
  backfill-vmap        dựng lịch sử VMAP bằng cách hoàn tác changeset từ file nền
  serve                mở dashboard http://127.0.0.1:8787
  status               xem lần chạy gần nhất
"""
import argparse
import datetime as dt
import sys

from . import config, pipeline, store


def main(argv=None):
    ap = argparse.ArgumentParser(prog="vmapgrowth", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config")
    ap.add_argument("-v", "--verbose", action="store_true")
    sp = ap.add_subparsers(dest="cmd", required=True)
    p = sp.add_parser("init"); p.add_argument("--force", action="store_true")
    sp.add_parser("run")
    p = sp.add_parser("metrics")
    p.add_argument("--source", choices=["osm", "vmap"], required=True)
    p.add_argument("--pbf", required=True)
    p.add_argument("--date", help="YYYY-MM-DD; mặc định lấy từ header file")
    p = sp.add_parser("backfill-osm")
    p.add_argument("--start", required=True)
    p.add_argument("--end")
    p.add_argument("--interval", default="P1W", choices=["P1D", "P1W", "P1M"])
    p.add_argument("--metrics", help="danh sách id, cách nhau dấu phẩy")
    p = sp.add_parser("backfill-vmap"); p.add_argument("--max-days", type=int)
    sp.add_parser("serve")
    sp.add_parser("status")
    a = ap.parse_args(argv)

    cfg = config.load(a.config)
    config.setup_logging(cfg, a.verbose)
    if a.cmd == "serve":
        from .server import serve
        return serve(cfg)
    ctx = pipeline.Ctx(cfg)
    try:
        if a.cmd == "init":
            pipeline.init(ctx, a.force)
        elif a.cmd == "run":
            return 0 if pipeline.run_all(ctx) else 1
        elif a.cmd == "metrics":
            from .sync import file_date
            d = dt.date.fromisoformat(a.date) if a.date else file_date(a.pbf)
            pipeline.process_file(ctx, a.source, a.pbf, d)
        elif a.cmd == "backfill-osm":
            from .backfill import QuotaExceeded, backfill_osm
            try:
                backfill_osm(ctx, dt.date.fromisoformat(a.start), dt.date.fromisoformat(a.end) if a.end else None,
                             a.interval, a.metrics.split(",") if a.metrics else None)
            except QuotaExceeded as e:
                print(e)
                return 2
        elif a.cmd == "backfill-vmap":
            from .vmap_history import backfill_vmap, fill_pre_history
            backfill_vmap(ctx, a.max_days)
            fill_pre_history(ctx)
        elif a.cmd == "status":
            for r in ctx.con.execute("SELECT source, min(date), max(date), count(DISTINCT date) FROM metrics_daily GROUP BY 1").fetchall():
                print("data  ", r)
            for r in ctx.con.execute("SELECT ts, date, source, step, status, seconds, left(message, 160) FROM runs ORDER BY ts DESC LIMIT 10").fetchall():
                print("run   ", r)
    finally:
        ctx.release()
    return 0


if __name__ == "__main__":
    sys.exit(main())
