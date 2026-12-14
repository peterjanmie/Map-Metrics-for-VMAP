"""Cập nhật file pbf trên máy bằng diff, không tải lại cả file."""
import datetime as dt
import logging
import os
import re
import shutil
import xml.etree.ElementTree as ET
from pathlib import Path

import osmium
import requests
from osmium.replication.server import ReplicationServer
from osmium.replication.utils import get_replication_header

LOG = logging.getLogger("vmapgrowth")
UA = "vmapgrowth/0.1 (+local metrics tool)"
__all__ = ["get_replication_header"]


# ---------------------------------------------------------------- replication (OSM / Geofabrik)
def file_date(pbf):
    h = get_replication_header(str(pbf))
    if h.timestamp:
        return h.timestamp.date()
    return dt.datetime.fromtimestamp(os.path.getmtime(pbf), dt.timezone.utc).date()


def replication_step(pbf, url=None):
    """Áp đúng 1 diff tiếp theo vào file. Trả về ngày mới của file hoặc None nếu đã mới nhất."""
    pbf = Path(pbf)
    h = get_replication_header(str(pbf))
    url = url or h.url
    if not url or h.sequence is None:
        raise RuntimeError(f"{pbf} không có replication header, hãy cấu hình replication_url")
    with ReplicationServer(url) as srv:
        srv.set_request_parameter("headers", {"User-Agent": UA})
        latest = srv.get_state_info()
        if latest is None:
            raise RuntimeError(f"Không đọc được state.txt từ {url}")
        if h.sequence >= latest.sequence:
            return None
        tmp = pbf.with_suffix(".new.pbf")
        if tmp.exists():
            tmp.unlink()
        nxt = h.sequence + 1
        r = srv.apply_diffs_to_file(str(pbf), str(tmp), nxt, end_id=nxt,
                                    extra_headers={"generator": "vmapgrowth"})
        if r is None:
            raise RuntimeError(f"Tải diff {nxt} thất bại")
    os.replace(tmp, pbf)
    d = file_date(pbf)
    LOG.info("Đã áp diff %d → %s (ngày %s)", nxt, pbf.name, d)
    return d


# ---------------------------------------------------------------- VMAP: changeset qua API v0.6
def _session(token):
    s = requests.Session()
    s.headers["User-Agent"] = UA
    if token:
        s.headers["Authorization"] = f"Bearer {token}"
    return s


def list_changesets(api, day, token=None, exclude_users=()):
    """Changeset đóng trong ngày `day` (UTC). API trả tối đa 100/lần → lùi dần mốc thời gian."""
    s = _session(token)
    start = dt.datetime.combine(day, dt.time(), dt.timezone.utc)
    end = start + dt.timedelta(days=1)
    seen, out, upper = set(), [], end
    while True:
        params = {"time": f"{start:%Y-%m-%dT%H:%M:%SZ},{upper:%Y-%m-%dT%H:%M:%SZ}", "closed": "true", "limit": 100}
        r = s.get(f"{api}/changesets.json", params=params, timeout=120)
        r.raise_for_status()
        batch = r.json().get("changesets", [])
        new = [c for c in batch if c["id"] not in seen]
        for c in new:
            seen.add(c["id"])
            if c.get("user") in exclude_users:
                continue
            closed = c.get("closed_at")
            # chỉ lấy changeset ĐÓNG trong ngày, để mỗi changeset thuộc đúng 1 ngày
            if closed and not (start <= dt.datetime.fromisoformat(closed.replace("Z", "+00:00")) < end):
                continue
            out.append(c)
        if len(batch) < 100 or not new:
            break
        oldest = min(dt.datetime.fromisoformat(c["created_at"].replace("Z", "+00:00")) for c in batch)
        if oldest <= start:
            break
        upper = oldest
    return out


def download_changesets(api, changesets, out_dir, token=None):
    s = _session(token)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    files = []
    for c in changesets:
        f = out_dir / f"{c['id']}.osc"
        if not f.exists() or f.stat().st_size == 0:
            r = s.get(f"{api}/changeset/{c['id']}/download", timeout=300)
            r.raise_for_status()
            f.write_bytes(r.content)
        files.append(f)
    return files


def apply_osc_files(pbf, osc_files, date_str):
    pbf = Path(pbf)
    if not osc_files:
        return
    tmp = pbf.with_suffix(".new.pbf")
    if tmp.exists():
        tmp.unlink()
    mr = osmium.MergeInputReader()
    for f in osc_files:
        mr.add_file(str(f))
    h = osmium.io.Header()
    h.set("generator", "vmapgrowth")
    h.set("osmosis_replication_timestamp", f"{date_str}T23:59:59Z")
    writer = osmium.io.Writer(str(tmp), h, True)
    try:
        mr.apply_to_reader(osmium.io.Reader(str(pbf)), writer, with_history=False)
    finally:
        writer.close()
    os.replace(tmp, pbf)
    LOG.info("Đã áp %d file osc vào %s", len(osc_files), pbf.name)


def changes_summary(osc_files):
    """Đếm số đối tượng tạo/sửa/xoá trong các file osc."""
    out = {"create": 0, "modify": 0, "delete": 0}
    for f in osc_files:
        for ev, el in ET.iterparse(f, events=("start",)):
            if el.tag in out:
                cur = el.tag
            elif el.tag in ("node", "way", "relation"):
                out[cur] += 1
    return out


# ---------------------------------------------------------------- VMAP: thư mục pbf hằng ngày
_DATE_RE = re.compile(r"(20\d{2})[-_]?([01]\d)[-_]?([0-3]\d)")


def dated_pbfs(folder, pattern):
    out = []
    for p in sorted(Path(folder).glob(pattern)):
        m = _DATE_RE.search(p.name)
        if m:
            d = dt.date(int(m[1]), int(m[2]), int(m[3]))
        else:
            d = file_date(p)
        out.append((d, p))
    out.sort()
    return out


