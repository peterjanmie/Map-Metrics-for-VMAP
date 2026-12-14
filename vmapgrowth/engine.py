"""Một lần đọc file pbf → giá trị 22 metric theo tỉnh + snapshot ID các way đường."""
import logging
import time
from array import array

import numpy as np
import osmium
from osmium.geom import haversine_distance

from .metrics_def import BIT, FILTER_KEYS, METRICS, SNAPSHOT_HW, node_metrics, relation_metrics, way_metrics

LOG = logging.getLogger("vmapgrowth")
HW_CODE = {h: i for i, h in enumerate(SNAPSHOT_HW)}


class Result:
    def __init__(self):
        self.values = {}       # (region_code, metric_id) -> value
        self.snapshot = None   # dict of numpy arrays: id, len_km, lon, lat, hw
        self.new_ways = []     # các way đường chưa có trong snapshot trước: dict
        self.stats = {}


def compute(pbf, regions, prev_ids=None, communes=None):
    t0 = time.time()
    lon, lat, mask, val = array("d"), array("d"), array("Q"), array("d")
    s_id, s_len, s_lon, s_lat, s_hw = array("q"), array("d"), array("d"), array("d"), array("B")
    rel_defer = []                       # (way_id, mask) cho relation có via/from là way
    new_ways = []
    prev = set(prev_ids.tolist()) if prev_ids is not None and len(prev_ids) else None

    idx = osmium.index.create_map("flex_mem")
    fp = (osmium.FileProcessor(str(pbf))
          .with_locations(idx)
          .with_filter(osmium.filter.KeyFilter(*FILTER_KEYS)))
    n_obj = 0
    for o in fp:
        n_obj += 1
        if o.is_node():
            m = node_metrics(o.tags)
            if m:
                loc = o.location
                lon.append(loc.lon); lat.append(loc.lat); mask.append(m); val.append(1.0)
        elif o.is_way():
            tags = o.tags
            ml, mc = way_metrics(tags)
            hw = tags.get("highway")
            snap = hw in HW_CODE
            if not (ml or mc or snap):
                continue
            nodes = o.nodes
            if len(nodes) < 1:
                continue
            try:
                mid = nodes[len(nodes) // 2].location
                x, y = mid.lon, mid.lat
                length = haversine_distance(nodes) / 1000.0 if (ml or snap) and len(nodes) > 1 else 0.0
            except osmium.InvalidLocationError:
                continue
            if ml:
                lon.append(x); lat.append(y); mask.append(ml); val.append(length)
            if mc:
                lon.append(x); lat.append(y); mask.append(mc); val.append(1.0)
            if snap:
                wid = o.id
                s_id.append(wid); s_len.append(length); s_lon.append(x); s_lat.append(y); s_hw.append(HW_CODE[hw])
                if prev is not None and wid not in prev:
                    try:
                        coords = [(n.lon, n.lat) for n in nodes]
                    except osmium.InvalidLocationError:
                        coords = []
                    new_ways.append(dict(way_id=wid, highway=hw, name=tags.get("name", ""),
                                         length_km=length, lon=x, lat=y, coords=coords))
        else:  # relation
            m = relation_metrics(o.tags)
            if not m:
                continue
            via_node = via_way = from_way = None
            for mem in o.members:
                if mem.role == "via":
                    if mem.type == "n":
                        via_node = mem.ref
                    elif mem.type == "w" and via_way is None:
                        via_way = mem.ref
                elif mem.role == "from" and mem.type == "w" and from_way is None:
                    from_way = mem.ref
                elif mem.type == "n" and via_node is None and m == BIT["signpost"]:
                    via_node = mem.ref
            placed = False
            if via_node is not None:
                try:
                    loc = idx.get(via_node)
                    lon.append(loc.lon); lat.append(loc.lat); mask.append(m); val.append(1.0)
                    placed = True
                except Exception:  # noqa: BLE001
                    pass
            if not placed:
                rel_defer.append((via_way or from_way or 0, m))
    t1 = time.time()

    # snapshot (sắp theo ID)
    sid = np.frombuffer(s_id, dtype=np.int64)
    order = np.argsort(sid, kind="stable")
    snap = dict(id=sid[order], len_km=np.frombuffer(s_len, dtype=np.float64)[order].astype(np.float32),
                lon=np.frombuffer(s_lon, dtype=np.float64)[order].astype(np.float32),
                lat=np.frombuffer(s_lat, dtype=np.float64)[order].astype(np.float32),
                hw=np.frombuffer(s_hw, dtype=np.uint8)[order])

    # relation có via là way: lấy vị trí giữa của way đó từ snapshot
    unplaced = 0
    for wid, m in rel_defer:
        i = np.searchsorted(snap["id"], wid) if wid else len(snap["id"])
        if i < len(snap["id"]) and snap["id"][i] == wid:
            lon.append(float(snap["lon"][i])); lat.append(float(snap["lat"][i])); mask.append(m); val.append(1.0)
        else:
            lon.append(float("nan")); lat.append(float("nan")); mask.append(m); val.append(1.0)
            unplaced += 1

    LON = np.frombuffer(lon, dtype=np.float64)
    LAT = np.frombuffer(lat, dtype=np.float64)
    MASK = np.frombuffer(mask, dtype=np.uint64)
    VAL = np.frombuffer(val, dtype=np.float64)
    ok = ~np.isnan(LON)
    reg = np.full(len(LON), -1, dtype=np.int32)
    reg[ok] = regions.assign(LON[ok], LAT[ok])
    t2 = time.time()

    reg_c = None
    if communes is not None:
        reg_c = np.full(len(LON), -1, dtype=np.int32)
        reg_c[ok] = communes.assign(LON[ok], LAT[ok])
    R = len(regions.codes)
    res = Result()
    for k, md in enumerate(METRICS):
        sel = (MASK >> np.uint64(k)) & np.uint64(1)
        w = VAL * sel.astype(np.float64)
        per = np.bincount(reg + 1, weights=w, minlength=R + 1)
        # "cả nước" = tổng các tỉnh (không tính đường nước láng giềng nằm ở rìa vùng cắt), khớp với cách ohsome đếm
        res.values[("VN", md["id"])] = float(per[1:].sum())
        for r in range(R):
            res.values[(regions.codes[r], md["id"])] = float(per[r + 1])
        if reg_c is not None:
            pc = np.bincount(reg_c + 1, weights=w, minlength=len(communes.codes) + 1)
            for r in np.nonzero(pc[1:])[0]:                      # chỉ lưu giá trị khác 0
                res.values[(communes.codes[r], md["id"])] = float(pc[r + 1])
    if new_ways:
        nx = np.array([w["lon"] for w in new_ways]); ny = np.array([w["lat"] for w in new_ways])
        rr = regions.assign(nx, ny)
        for w, r in zip(new_ways, rr):
            w["region"] = regions.codes[r] if r >= 0 else ""
    res.snapshot = snap
    res.new_ways = new_ways
    res.stats = dict(objects=n_obj, rows=len(LON), outside=int((reg < 0).sum()), unplaced_rel=unplaced,
                     snapshot_ways=len(sid), new_ways=len(new_ways),
                     read_s=round(t1 - t0, 1), assign_s=round(t2 - t1, 1), total_s=round(time.time() - t0, 1))
    LOG.info("Metrics %s: %s", pbf, res.stats)
    return res
