"""So khớp hình học: đường mới trên OSM đã có trong VMAP chưa.

Không so theo ID: sau khi ngừng đồng bộ (05/11/2026), VMAP và OSM cùng cấp ID mới tiếp từ một mốc
nên một ID có thể là hai đối tượng khác nhau.
Cách làm: đọc file pbf VMAP 1 lần, lấy các way đường nằm gần những đường OSM mới,
tính tỷ lệ chiều dài đường OSM nằm trong vùng đệm BUFFER_M quanh đường VMAP.
"""
import logging
import math
import time

import osmium
import shapely
from shapely.geometry import LineString

from .metrics_def import SNAPSHOT_HW

LOG = logging.getLogger("vmapgrowth")
BUFFER_M = 15.0
MATCHED, PARTIAL = 0.8, 0.2
_HW = set(SNAPSHOT_HW)


def coverage(vmap_pbf, new_ways):
    """Trả về list coverage (0..1) tương ứng new_ways; None nếu way không có hình học."""
    t0 = time.time()
    geoms, idx = [], []
    for i, w in enumerate(new_ways):
        if len(w.get("coords") or []) >= 2:
            geoms.append(LineString(w["coords"]))
            idx.append(i)
    out = [None] * len(new_ways)
    if not geoms:
        return out
    lat0 = sum(g.centroid.y for g in geoms) / len(geoms)
    buf_deg = BUFFER_M / 111_320.0 / max(math.cos(math.radians(lat0)), 0.5)   # dư một chút theo kinh độ
    tree = shapely.STRtree([g.buffer(buf_deg) for g in geoms])
    x0, y0, x1, y1 = shapely.total_bounds(geoms)
    cand = [[] for _ in geoms]
    fp = (osmium.FileProcessor(str(vmap_pbf), osmium.osm.NODE | osmium.osm.WAY)
          .with_locations().with_filter(osmium.filter.KeyFilter("highway")))
    for w in fp:
        if not w.is_way() or w.tags.get("highway") not in _HW:
            continue
        try:
            pts = [(n.lon, n.lat) for n in w.nodes]
        except osmium.InvalidLocationError:
            continue
        if len(pts) < 2:
            continue
        xs = [p[0] for p in pts]; ys = [p[1] for p in pts]
        bx0, by0, bx1, by1 = min(xs), min(ys), max(xs), max(ys)
        if bx1 < x0 - buf_deg or bx0 > x1 + buf_deg or by1 < y0 - buf_deg or by0 > y1 + buf_deg:
            continue
        hits = tree.query(shapely.box(bx0, by0, bx1, by1))
        if len(hits):
            ls = LineString(pts)
            for h in hits:
                cand[h].append(ls)
    for k, g in enumerate(geoms):
        if not cand[k] or g.length == 0:
            out[idx[k]] = 0.0
            continue
        zone = shapely.union_all([c.buffer(buf_deg) for c in cand[k]])
        out[idx[k]] = min(1.0, g.intersection(zone).length / g.length)
    LOG.info("So khớp hình học %d đường OSM mới với VMAP (%.0fs)", len(geoms), time.time() - t0)
    return out


def status_of(cov):
    if cov is None:
        return "unknown"
    if cov >= MATCHED:
        return "matched"
    if cov >= PARTIAL:
        return "partial"
    return "missing_in_vmap"
