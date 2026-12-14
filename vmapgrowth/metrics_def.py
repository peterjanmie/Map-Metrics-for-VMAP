"""Định nghĩa 22 metric theo tag chuẩn OSM.

Mỗi metric có:
  - unit: 'km' (tổng chiều dài) hoặc '' (đếm số đối tượng)
  - desc: mô tả hiển thị trên dashboard
  - ohsome: (loại, filter) để lấy lịch sử phía OSM qua ohsome API (backfill)
Logic Python trong engine (way_metrics / node_metrics / relation_metrics) phải khớp với filter ohsome.
"""

NAV_HW = {
    "motorway", "motorway_link", "trunk", "trunk_link", "primary", "primary_link",
    "secondary", "secondary_link", "tertiary", "tertiary_link", "unclassified",
    "residential", "living_street", "service", "road",
}
NONNAV_HW = {"footway", "cycleway", "pedestrian", "path", "steps", "bridleway", "corridor"}
OFF_HW = {"track"}
SNAPSHOT_HW = sorted(NAV_HW | NONNAV_HW | OFF_HW)   # các loại đường lưu snapshot ID
POI_KEYS = ("amenity", "shop", "tourism", "office", "leisure", "healthcare", "craft", "historic")
FILTER_KEYS = ("highway", "barrier", "type", "addr:housenumber", "junction") + POI_KEYS

_NAV_F = ("highway in (" + ", ".join(sorted(NAV_HW)) + ") and not access in (no, private) and not area=yes")
_W = "type:way and "
_POI_F = "(" + " or ".join(f"{k}=*" for k in POI_KEYS) + ")"

METRICS = [
    dict(id="nav", name="Navigable Road", unit="km",
         desc="Đường xe chạy được: highway ∈ motorway…residential, living_street, service, road; trừ access=no/private, area=yes",
         ohsome=("length", _W + _NAV_F)),
    dict(id="named", name="Named Road", unit="km", desc="Đường xe chạy được có name=*",
         ohsome=("length", _W + _NAV_F + " and name=*")),
    dict(id="oneway", name="One Way", unit="km", desc="Đường xe chạy được có oneway=yes/1/-1/true",
         ohsome=("length", _W + _NAV_F + " and oneway in (yes, 1, -1, true)")),
    dict(id="tr", name="Turn Restriction", unit="", desc="Số relation type=restriction",
         ohsome=("count", "type:relation and type=restriction")),
    dict(id="trt", name="Time Based Turn Restriction", unit="",
         desc="Cấm rẽ có điều kiện thời gian: restriction:conditional / day_on / hour_on",
         ohsome=("count", "type:relation and type=restriction and (restriction:conditional=* or day_on=* or hour_on=*)")),
    dict(id="gate", name="Gate", unit="", desc="Node barrier=gate",
         ohsome=("count", "type:node and barrier=gate")),
    dict(id="speed", name="Speed Limit", unit="km", desc="Đường xe chạy được có maxspeed=*",
         ohsome=("length", _W + _NAV_F + " and maxspeed=*")),
    dict(id="stop", name="Stop Sign", unit="", desc="Node highway=stop",
         ohsome=("count", "type:node and highway=stop")),
    dict(id="sig", name="Traffic Light", unit="", desc="Node highway=traffic_signals",
         ohsome=("count", "type:node and highway=traffic_signals")),
    dict(id="hov", name="HOV Lane", unit="km", desc="Đường có hov=* / hov:lanes=* / lanes:bus=* / busway=*",
         ohsome=("length", _W + "highway=* and (hov=* or hov:lanes=* or lanes:bus=* or busway=*)")),
    dict(id="toll", name="Toll Road", unit="km", desc="Đường xe chạy được có toll=yes",
         ohsome=("length", _W + _NAV_F + " and toll=yes")),
    dict(id="off", name="Off Road", unit="km", desc="highway=track",
         ohsome=("length", _W + "highway=track")),
    dict(id="bridge", name="Bridge/Tunnel", unit="km", desc="Đường xe chạy được có bridge=* hoặc tunnel=* (khác no)",
         ohsome=("length", _W + _NAV_F + " and ((bridge=* and not bridge=no) or (tunnel=* and not tunnel=no))")),
    dict(id="nonnav", name="Non-navigable Road", unit="km",
         desc="highway ∈ footway, cycleway, pedestrian, path, steps, bridleway, corridor",
         ohsome=("length", _W + "highway in (" + ", ".join(sorted(NONNAV_HW)) + ")")),
    dict(id="unnamed", name="Unnamed Road", unit="km", desc="Đường xe chạy được không có name=* (trừ noname=yes)",
         ohsome=("length", _W + _NAV_F + " and not name=* and not noname=yes")),
    dict(id="signpost", name="Signpost", unit="",
         desc="Số way có destination=* / destination:ref=* và relation type=destination_sign",
         ohsome=("count", "(type:way and highway=* and (destination=* or destination:ref=*)) or (type:relation and type=destination_sign)")),
    dict(id="lanes", name="Lane Count", unit="km", desc="Đường xe chạy được có lanes=*",
         ohsome=("length", _W + _NAV_F + " and lanes=*")),
    dict(id="turnlane", name="Turn Lane", unit="km",
         desc="Đường xe chạy được có turn:lanes=* (kể cả :forward/:backward)",
         ohsome=("length", _W + _NAV_F + " and (turn:lanes=* or turn:lanes:forward=* or turn:lanes:backward=*)")),
    dict(id="exit", name="Motorway Exit", unit="", desc="Node highway=motorway_junction",
         ohsome=("count", "type:node and highway=motorway_junction")),
    dict(id="round", name="Roundabout", unit="", desc="Số way junction=roundabout",
         ohsome=("count", _W + "junction=roundabout")),
    dict(id="poi", name="POI", unit="",
         desc="Node / way có " + ", ".join(POI_KEYS),
         ohsome=("count", "(type:node or type:way) and " + _POI_F)),
    dict(id="addr", name="Address", unit="", desc="Node / way có addr:housenumber=*",
         ohsome=("count", "(type:node or type:way) and addr:housenumber=*")),
]
# ---------------------------------------------------------------- mô tả hiển thị (popup "?" kiểu Telenav)
_NAV_LIST = " / ".join(sorted(NAV_HW))
_NAVROWS = [["way", "highway", _NAV_LIST], ["", "access", "khác no / private"], ["", "area", "khác yes"]]


def _nav_and(*extra):
    return [_NAVROWS + [["", k, v] for k, v in extra]]


ABOUT = {
    "nav": ("Đường mà xe cơ giới (ô tô, xe máy) đi được. Gồm các loại highway: motorway, trunk, primary, secondary, "
            "tertiary, unclassified, residential, living_street, service, road và các đường nhánh (_link) nối chúng. "
            "Không tính đường cấm (access=no/private) và quảng trường dạng vùng (area=yes).",
            [_NAVROWS]),
    "named": ("Phần đường xe chạy được (Navigable Road) đã có tên.", _nav_and(("name", "* (có giá trị bất kỳ)"))),
    "oneway": ("Phần đường xe chạy được được đánh dấu là đường một chiều.",
               _nav_and(("oneway", "yes / 1 / -1 / true"))),
    "tr": ("Số biển cấm rẽ / bắt buộc rẽ tại nút giao (no_left_turn, no_u_turn, only_straight_on…).",
           [[["relation", "type", "restriction"]]]),
    "trt": ("Số cấm rẽ chỉ áp dụng theo khung giờ hoặc theo ngày.",
            [[["relation", "type", "restriction"], ["", "restriction:conditional", "*"]],
             [["relation", "type", "restriction"], ["", "day_on", "*"]],
             [["relation", "type", "restriction"], ["", "hour_on", "*"]]]),
    "gate": ("Số cổng chắn trên đường (cổng khu dân cư, cổng cơ quan…).", [[["node", "barrier", "gate"]]]),
    "speed": ("Phần đường xe chạy được đã có giới hạn tốc độ.", _nav_and(("maxspeed", "*"))),
    "stop": ("Số biển STOP (dừng lại).", [[["node", "highway", "stop"]]]),
    "sig": ("Số đèn tín hiệu giao thông.", [[["node", "highway", "traffic_signals"]]]),
    "hov": ("Đường có làn ưu tiên xe nhiều người hoặc làn riêng cho xe buýt.",
            [[["way", "highway", "*"], ["", k, "*"]] for k in ("hov", "hov:lanes", "lanes:bus", "busway")]),
    "toll": ("Phần đường xe chạy được có thu phí.", _nav_and(("toll", "yes"))),
    "off": ("Đường đất, đường mòn nông/lâm nghiệp (đường không trải nhựa cho xe chuyên dụng).",
            [[["way", "highway", "track"]]]),
    "bridge": ("Phần đường xe chạy được nằm trên cầu hoặc trong hầm.",
               _nav_and(("bridge", "khác no")) + _nav_and(("tunnel", "khác no"))),
    "nonnav": ("Đường không dành cho xe cơ giới: vỉa hè, đường đi bộ, đường xe đạp, bậc thang…",
               [[["way", "highway", " / ".join(sorted(NONNAV_HW))]]]),
    "unnamed": ("Phần đường xe chạy được CHƯA có tên – cho biết còn bao nhiêu đường cần bổ sung tên.",
                _nav_and(("name", "(không có)"), ("noname", "khác yes"))),
    "signpost": ("Số biển chỉ hướng / thông tin hướng đi (thường ở nút giao, lối ra cao tốc).",
                 [[["way", "highway", "*"], ["", "destination", "*"]],
                  [["way", "highway", "*"], ["", "destination:ref", "*"]],
                  [["relation", "type", "destination_sign"]]]),
    "lanes": ("Phần đường xe chạy được đã có số làn xe.", _nav_and(("lanes", "*"))),
    "turnlane": ("Phần đường xe chạy được có chỉ dẫn làn rẽ (làn rẽ trái / đi thẳng / rẽ phải).",
                 _nav_and(("turn:lanes", "*")) + _nav_and(("turn:lanes:forward", "*")) + _nav_and(("turn:lanes:backward", "*"))),
    "exit": ("Số nút ra / vào đường cao tốc.", [[["node", "highway", "motorway_junction"]]]),
    "round": ("Số đoạn đường thuộc vòng xuyến / bùng binh.", [[["way", "junction", "roundabout"]]]),
    "poi": ("Số điểm quan tâm: quán ăn, cửa hàng, khách sạn, văn phòng, bệnh viện, di tích…",
            [[["node, way", k, "*"]] for k in POI_KEYS]),
    "addr": ("Số địa chỉ có số nhà (điểm hoặc toà nhà).", [[["node, way", "addr:housenumber", "*"]]]),
}
for _m in METRICS:
    _m["about"], _m["rules"] = ABOUT[_m["id"]]
    _what = "cộng chiều dài (km)" if _m["unit"] == "km" else "đếm số lượng"
    _m["how"] = (f"Cách tính: {_what} của mọi đối tượng thoả MỘT trong các nhóm điều kiện dưới đây "
                 "(các dòng trong cùng nhóm phải thoả đồng thời). Mỗi đối tượng được tính vào tỉnh chứa điểm giữa của nó. "
                 "Áp dụng giống nhau cho cả VMAP và OSM.")

BIT = {m["id"]: 1 << i for i, m in enumerate(METRICS)}
IDS = [m["id"] for m in METRICS]

_ONEWAY = {"yes", "1", "-1", "true"}


def _has_poi(tags):
    for k in POI_KEYS:
        if k in tags:
            return True
    return False


def way_metrics(tags):
    """Trả về (mask_len, mask_count) cho một way."""
    hw = tags.get("highway")
    ml = mc = 0
    if hw:
        nav = hw in NAV_HW and tags.get("access") not in ("no", "private") and tags.get("area") != "yes"
        if nav:
            ml |= BIT["nav"]
            if "name" in tags:
                ml |= BIT["named"]
            elif tags.get("noname") != "yes":
                ml |= BIT["unnamed"]
            if tags.get("oneway") in _ONEWAY:
                ml |= BIT["oneway"]
            if "maxspeed" in tags:
                ml |= BIT["speed"]
            if tags.get("toll") == "yes":
                ml |= BIT["toll"]
            b, t = tags.get("bridge"), tags.get("tunnel")
            if (b and b != "no") or (t and t != "no"):
                ml |= BIT["bridge"]
            if "lanes" in tags:
                ml |= BIT["lanes"]
            if "turn:lanes" in tags or "turn:lanes:forward" in tags or "turn:lanes:backward" in tags:
                ml |= BIT["turnlane"]
        if "hov" in tags or "hov:lanes" in tags or "lanes:bus" in tags or "busway" in tags:
            ml |= BIT["hov"]
        if hw in OFF_HW:
            ml |= BIT["off"]
        elif hw in NONNAV_HW:
            ml |= BIT["nonnav"]
        if "destination" in tags or "destination:ref" in tags:
            mc |= BIT["signpost"]
    if tags.get("junction") == "roundabout":
        mc |= BIT["round"]
    if _has_poi(tags):
        mc |= BIT["poi"]
    if "addr:housenumber" in tags:
        mc |= BIT["addr"]
    return ml, mc


_NODE_HW = {"stop": "stop", "traffic_signals": "sig", "motorway_junction": "exit"}


def node_metrics(tags):
    m = 0
    hw = tags.get("highway")
    if hw in _NODE_HW:
        m |= BIT[_NODE_HW[hw]]
    if tags.get("barrier") == "gate":
        m |= BIT["gate"]
    if _has_poi(tags):
        m |= BIT["poi"]
    if "addr:housenumber" in tags:
        m |= BIT["addr"]
    return m


def relation_metrics(tags):
    t = tags.get("type")
    if t == "restriction":
        m = BIT["tr"]
        if "restriction:conditional" in tags or "day_on" in tags or "hour_on" in tags:
            m |= BIT["trt"]
        return m
    if t == "destination_sign":
        return BIT["signpost"]
    return 0
