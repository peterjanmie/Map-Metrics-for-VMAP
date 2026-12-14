"""Ranh giới hành chính: tự trích từ pbf OSM hoặc đọc GeoJSON có sẵn; gán điểm vào tỉnh."""
import json
import logging
import re
import unicodedata

import numpy as np
import osmium
import requests
import shapely
from shapely.geometry import Polygon, mapping, shape

LOG = logging.getLogger("vmapgrowth")
SIMPLIFY_DEG = 0.0003   # ~30 m, đủ để gán điểm, giảm mạnh số đỉnh


def _slug(s):
    s = unicodedata.normalize("NFD", s.replace("đ", "d").replace("Đ", "D"))
    s = "".join(c for c in s if unicodedata.category(c) != "Mn")
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")


def _parse_poly(text):
    """Định dạng .poly của osmosis/Geofabrik → shapely MultiPolygon."""
    polys, cur, outer, lines = [], [], True, text.splitlines()[1:]
    for ln in lines:
        ln = ln.strip()
        if not ln:
            continue
        if ln == "END":
            if cur:
                polys.append((outer, cur))
                cur = []
            continue
        parts = ln.split()
        if len(parts) == 1:
            outer = not parts[0].startswith("!")
            continue
        cur.append((float(parts[0]), float(parts[1])))
    shells = [Polygon(c) for o, c in polys if o and len(c) >= 3]
    holes = [Polygon(c) for o, c in polys if not o and len(c) >= 3]
    g = shapely.union_all(shells)
    for h in holes:
        g = g.difference(h)
    return g


def extract_provinces(pbf, out_path, poly_url):
    LOG.info("Trích ranh giới tỉnh (admin_level=4) từ %s …", pbf)
    country = _parse_poly(requests.get(poly_url, timeout=60).text)
    wkb = osmium.geom.WKBFactory()
    found = []
    fp = (osmium.FileProcessor(str(pbf))
          .with_areas(osmium.filter.TagFilter(("boundary", "administrative")))
          .with_filter(osmium.filter.EntityFilter(osmium.osm.AREA)))
    for a in fp:
        if a.tags.get("admin_level") != "4" or a.from_way():
            continue
        try:
            g = shapely.from_wkb(bytes.fromhex(wkb.create_multipolygon(a)))
        except Exception as e:  # noqa: BLE001
            LOG.warning("Bỏ qua %s: %s", a.tags.get("name"), e)
            continue
        iso = a.tags.get("ISO3166-2", "")
        if iso and not iso.startswith("VN"):
            continue
        if not country.contains(g.representative_point()):
            continue
        name = a.tags.get("name:vi") or a.tags.get("name") or f"rel{a.orig_id()}"
        found.append(dict(type="Feature",
                          properties=dict(code=iso or _slug(name), name=name, osm_relation=a.orig_id()),
                          geometry=mapping(g)))
    found.extend(_repair_missing(pbf, country, {f["properties"]["osm_relation"] for f in found}))
    found.sort(key=lambda f: f["properties"]["name"])
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(dict(type="FeatureCollection", features=found), f, ensure_ascii=False)
    LOG.info("Đã lưu %d tỉnh vào %s", len(found), out_path)
    return len(found)


def _repair_missing(pbf, country, have):
    """Tỉnh có relation nhưng không ghép được multipolygon (thiếu way ngoài vùng trích, vd. đảo xa):
    ghép lại từ các way còn có bằng polygonize."""
    rels = {}
    for r in osmium.FileProcessor(str(pbf), osmium.osm.RELATION).with_filter(
            osmium.filter.TagFilter(("admin_level", "4"))):
        if r.tags.get("boundary") != "administrative" or r.id in have:
            continue
        iso = r.tags.get("ISO3166-2", "")
        if not iso.startswith("VN"):
            continue
        rels[r.id] = (iso, r.tags.get("name:vi") or r.tags.get("name"),
                      [m.ref for m in r.members if m.type == "w" and m.role in ("outer", "")])
    if not rels:
        return []
    need = {w for _, _, ws in rels.values() for w in ws}
    lines = {}
    for w in osmium.FileProcessor(str(pbf), osmium.osm.NODE | osmium.osm.WAY).with_locations():
        if w.is_way() and w.id in need:
            try:
                lines[w.id] = shapely.LineString([(n.lon, n.lat) for n in w.nodes])
            except Exception:  # noqa: BLE001
                pass
    out = []
    for rid, (iso, name, ws) in rels.items():
        ls = [lines[w] for w in ws if w in lines]
        g = shapely.union_all(list(shapely.polygonize(ls).geoms)) if ls else None
        if g is None or g.is_empty:
            LOG.warning("Không ghép được %s", name)
            continue
        if not country.contains(g.representative_point()):
            continue
        LOG.info("Đã ghép lại %s từ %d/%d way", name, len(ls), len(ws))
        out.append(dict(type="Feature", properties=dict(code=iso, name=name, osm_relation=rid, repaired=True),
                        geometry=mapping(g)))
    return out


class Regions:
    def __init__(self, geojson_path, cell=0.02):
        with open(geojson_path, encoding="utf-8") as f:
            fc = json.load(f)
        self.codes = [ft["properties"]["code"] for ft in fc["features"]]
        self.names = [ft["properties"]["name"] for ft in fc["features"]]
        self.parents = [ft["properties"].get("province", "") for ft in fc["features"]]
        geoms = [shape(ft["geometry"]) for ft in fc["features"]]
        self.geoms = [g.simplify(SIMPLIFY_DEG, preserve_topology=True) for g in geoms]
        self.tree = shapely.STRtree(self.geoms)
        self._build_grid(cell)

    def _build_grid(self, cell):
        """Lưới ô vuông: ô nằm trọn trong 1 tỉnh → gán thẳng, khỏi kiểm tra polygon."""
        x0, y0, x1, y1 = shapely.total_bounds(self.geoms)
        nx, ny = int((x1 - x0) / cell) + 1, int((y1 - y0) / cell) + 1
        ix, iy = np.meshgrid(np.arange(nx), np.arange(ny), indexing="ij")
        ix, iy = ix.ravel(), iy.ravel()
        boxes = shapely.box(x0 + ix * cell, y0 + iy * cell, x0 + (ix + 1) * cell, y0 + (iy + 1) * cell)
        grid = np.full(nx * ny, -1, dtype=np.int32)
        ib, ig = self.tree.query(boxes, predicate="within")
        grid[ib] = ig
        self.grid = grid.reshape(nx, ny)
        self.gparams = (x0, y0, cell, nx, ny)

    def assign(self, lon, lat):
        """Trả về chỉ số tỉnh cho từng điểm (-1 nếu nằm ngoài)."""
        lon, lat = np.asarray(lon, dtype=np.float64), np.asarray(lat, dtype=np.float64)
        x0, y0, cell, nx, ny = self.gparams
        gx = np.floor((lon - x0) / cell).astype(np.int64)
        gy = np.floor((lat - y0) / cell).astype(np.int64)
        inb = (gx >= 0) & (gx < nx) & (gy >= 0) & (gy < ny)
        out = np.full(len(lon), -1, dtype=np.int32)
        out[inb] = self.grid[gx[inb], gy[inb]]
        rest = np.nonzero(inb & (out < 0))[0]
        step = 500_000
        for s in range(0, len(rest), step):
            sel = rest[s:s + step]
            ip, ig = self.tree.query(shapely.points(lon[sel], lat[sel]), predicate="intersects")
            out[sel[ip]] = ig
        return out

    def feature_collection(self, tolerance=0.003):
        feats = []
        for c, n, g in zip(self.codes, self.names, self.geoms):
            feats.append(dict(type="Feature", properties=dict(id=c, name=n),
                              geometry=mapping(g.simplify(tolerance, preserve_topology=True))))
        return dict(type="FeatureCollection", features=feats)


def extract_communes(pbf, provinces_geojson, out_path):
    """Xã/phường (admin_level=6 sau sắp xếp 2025, không còn cấp huyện) nằm trong 34 tỉnh → GeoJSON, kèm tỉnh cha."""
    prov = Regions(provinces_geojson)
    wkb = osmium.geom.WKBFactory()
    fp = (osmium.FileProcessor(str(pbf))
          .with_areas(osmium.filter.TagFilter(("boundary", "administrative")))
          .with_filter(osmium.filter.EntityFilter(osmium.osm.AREA)))
    feats, skipped = [], 0
    for a in fp:
        if a.tags.get("admin_level") != "6" or a.from_way():
            continue
        try:
            g = shapely.from_wkb(bytes.fromhex(wkb.create_multipolygon(a)))
        except Exception:  # noqa: BLE001
            skipped += 1
            continue
        p = g.representative_point()
        pi = prov.assign([p.x], [p.y])[0]
        if pi < 0:
            continue                      # nằm ngoài 34 tỉnh (nước láng giềng)
        name = a.tags.get("name:vi") or a.tags.get("name") or f"rel{a.orig_id()}"
        feats.append(dict(type="Feature",
                          properties=dict(code=f"C{a.orig_id()}", name=name, province=prov.codes[pi],
                                          osm_relation=a.orig_id()),
                          geometry=mapping(g.simplify(SIMPLIFY_DEG, preserve_topology=True))))
    feats.sort(key=lambda f: (f["properties"]["province"], f["properties"]["name"]))
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(dict(type="FeatureCollection", features=feats), f, ensure_ascii=False)
    LOG.info("Đã lưu %d xã/phường vào %s (không ghép được hình học: %d)", len(feats), out_path, skipped)
    return len(feats)
