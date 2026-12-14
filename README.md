# Vmap Growth

So sánh tăng trưởng dữ liệu bản đồ **VMAP** với **OSM public** theo ngày, theo 22 metric kiểu Telenav, cho 34 tỉnh/thành. Có dashboard xem theo ngày/tuần/tháng/quý.

## Cách hoạt động

```
Mỗi ngày (15:30) → python -m vmapgrowth run
  VMAP: lấy thay đổi trong ngày (changeset API / replication / thư mục pbf) → áp vào pbf trên máy
  OSM : tải diff hằng ngày của Geofabrik (~vài MB) → áp vào data/osm/vietnam-latest.osm.pbf
  → đọc mỗi file 1 lần (pyosmium) → 22 metric × 34 tỉnh → DuckDB (data/vmapgrowth.duckdb)
  → change feed: way đường mới trên OSM mà VMAP chưa có (so khớp hình học, vùng đệm 15 m; không so theo ID
    vì sau 05/11/2026 VMAP và OSM cấp ID mới trùng dải nhau)
Dashboard: python -m vmapgrowth serve → http://127.0.0.1:8787
```

- Không tải lại file pbf OSM 335 MB: chỉ tải 1 lần, sau đó mỗi ngày chỉ tải diff.
- Changeset VMAP và diff chỉ tải tạm để áp thẳng vào pbf rồi xoá ngay (`data/tmp/`), máy chỉ giữ file pbf luôn mới nhất.
- Máy tắt vài ngày: lần chạy sau tự áp từng diff một và tính đủ từng ngày bị lỡ.
- Một ngày dữ liệu tính khoảng 3–5 phút, RAM khoảng 4–6 GB. Bù nhiều ngày thì nhân lên (9 ngày ≈ 30–45 phút).
- Trong lúc `run` ghi DuckDB, dashboard không đọc được (DuckDB chỉ cho một tiến trình ghi); xong thì tải lại trang.

## Yêu cầu

| Thứ | Chi tiết |
|---|---|
| Python | 3.9 trở lên (đã chạy trên 3.9) |
| Thư viện | `pip install -r requirements.txt` → `osmium`, `duckdb`, `shapely`, `numpy`, `requests`, `pyyaml` |
| RAM / ổ đĩa | ≥ 8 GB RAM (tính metric dùng 4–6 GB); ≈ 2 GB trống cho `data/` |
| Mạng | Internet (Geofabrik, ohsome) + **VPN công ty** (để gọi `https://osm.vmaps.vn` lấy changeset VMAP) |
| Hệ điều hành | macOS (launchd) hoặc Windows (Task Scheduler). Linux chạy được bằng cron/systemd |

> Đặt dự án **ngoài** `~/Documents`, `~/Desktop`, `~/Downloads` trên macOS: tiến trình nền (launchd/cron) bị hệ điều hành chặn đọc các thư mục này.

## Cài đặt (lần đầu)

```bash
git clone <repo> ~/vmap_growth && cd ~/vmap_growth
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

Các lệnh dưới đây chạy bằng `.venv/bin/python -m vmapgrowth ...` (hoặc `source .venv/bin/activate` rồi `python -m vmapgrowth ...`).

## Dữ liệu cần tải

Thư mục `data/` **không nằm trong git** (≈ 2 GB, sinh ra khi chạy; các file `.pbf` vượt giới hạn 100 MB của GitHub nên **phải tự tải về**, xem bảng dưới). Người mới có hai cách:

**Cách nhanh nhất:** xin người đang chạy tool nén thư mục `data/` (bỏ `data/snapshots` cũng được, bỏ `data/vmap/hist`) và giải nén vào `./data`. Có sẵn lịch sử metric nên dashboard xem được ngay.

**Cách dựng từ đầu:**

| # | Cần tải | Lấy ở đâu | Đặt vào | Dung lượng |
|---|---|---|---|---|
| 1 | OSM Việt Nam | https://download.geofabrik.de/asia/vietnam-latest.osm.pbf | `data/osm/vietnam-latest.osm.pbf` | ≈ 335 MB |
| 2 | VMAP road pbf nền | kho dữ liệu nội bộ VMAP (bản PROD), hỏi team VMAP | `data/vmap/vmap.osm.pbf` **và** một bản sao `data/vmap/base_snapshot.osm.pbf` | ≈ 317 MB × 2 |
| 3 | Ranh giới tỉnh + xã/phường | **không cần tải tay**: `init` tự trích từ pbf OSM (và tải `vietnam.poly` từ Geofabrik) | `data/regions/*.geojson` | ≈ 26 MB |
| 4 | ohsome API key (lịch sử OSM) | đăng ký miễn phí https://account.heigit.org/signup | biến môi trường `OHSOME_API_KEY` | – |

Lưu ý quan trọng:

- File ở mục 1 phải là bản **Geofabrik** (có replication header) để tool biết URL diff và số thứ tự diff.
- File ở mục 2 phải khớp với `vmap.base_timestamp` trong `config.yaml` (thời điểm file phản ánh, xem ở header pbf). Nếu bạn dùng bản pbf khác ngày, **sửa `base_timestamp`** cho đúng, nếu không changeset sẽ bị áp thiếu hoặc áp trùng. `base_snapshot.osm.pbf` là bản bất biến, **đừng xoá/sửa**: `vmap.osm.pbf` bị thay đổi dần mỗi ngày.
- Token VMAP: đọc API không cần token, nhưng phải **bật VPN công ty**.
- Backfill OSM qua ohsome: mỗi ngày khoảng 250 request, lấy đủ mất 3–4 ngày (xem phần dưới). Không có key thì `run` tự bỏ qua bước này (không báo lỗi), dashboard chỉ có lịch sử OSM từ ngày bắt đầu chạy. Muốn tắt hẳn thì đặt `backfill.enabled: false`.

### Chạy lần đầu (dựng từ đầu)

```bash
export OHSOME_API_KEY=<key>                 # nếu dùng backfill OSM
python -m vmapgrowth init                   # trích ranh giới 34 tỉnh + xã/phường, tạo DB
# tính mốc ban đầu cho 2 nguồn (ngày = ngày file phản ánh)
python -m vmapgrowth -v metrics --source osm  --pbf data/osm/vietnam-latest.osm.pbf --date <YYYY-MM-DD>
python -m vmapgrowth -v metrics --source vmap --pbf data/vmap/base_snapshot.osm.pbf --date <YYYY-MM-DD>
python -m vmapgrowth -v backfill-vmap       # (cần VPN) dựng lịch sử VMAP từ 05/11/2026, ~2 giờ, chạy lại được nếu bị ngắt
python -m vmapgrowth run                    # bù các ngày bị lỡ đến hôm nay
python -m vmapgrowth serve                  # mở dashboard
```

## Chạy tự động

**macOS** (launchd, không cần sudo):

```bash
export OHSOME_API_KEY=<key>      # nếu cần; script chép vào agent vì launchd không thừa hưởng biến môi trường
bash deploy/install_macos.sh     # cài: daily 15:30 + dashboard khi đăng nhập
bash deploy/install_macos.sh uninstall
```

Máy ngủ/tắt lúc 15:30 thì chạy bù khi máy bật lại, và tool tự bù các ngày bị lỡ. Log: `data/logs/launchd_daily.log`, `data/logs/launchd_dashboard.log`.

**Windows:** chạy `register_tasks.ps1` (Task "VmapGrowth Daily" lúc 15:30 + "VmapGrowth Dashboard" khi đăng nhập). Gỡ:

```powershell
Unregister-ScheduledTask -TaskName "VmapGrowth Daily","VmapGrowth Dashboard" -Confirm:$false
```

## Lệnh

| Lệnh | Việc |
|---|---|
| `python -m vmapgrowth init` | Tạo DB, trích ranh giới 34 tỉnh + xã/phường từ pbf OSM |
| `python -m vmapgrowth run` | Cập nhật hằng ngày (lịch tự động gọi) |
| `python -m vmapgrowth metrics --source vmap --pbf <file> --date YYYY-MM-DD` | Tính cho 1 file pbf bất kỳ |
| `python -m vmapgrowth backfill-osm --start 2025-01-01 --interval P1W` | Lấy lịch sử OSM qua ohsome API v2 |
| `python -m vmapgrowth backfill-vmap` | Dựng lịch sử VMAP bằng cách hoàn tác changeset (cần VPN) |
| `python -m vmapgrowth serve` | Mở dashboard http://127.0.0.1:8787 |
| `python -m vmapgrowth status` | Xem dữ liệu đang có và các lần chạy gần nhất |

Log ở `data/logs/`.

## Bật nguồn VMAP (`config.yaml` → `vmap`)

Đặt `enabled: true` và chọn `mode`:

- **`changesets`** (đang dùng): `pbf` = file pbf VMAP nền (`data/vmap/vmap.osm.pbf`), `base_timestamp` = thời điểm file nền
  phản ánh (lấy từ header pbf). Mỗi ngày tool gọi `GET https://osm.vmaps.vn/api/0.6/changesets` rồi
  `GET /changeset/{id}/download` và áp osmChange vào file nền, bắt đầu đúng từ `base_timestamp`.
  Đọc không cần token nhưng **phải bật VPN công ty**. VMAP đã ngừng đồng bộ từ OSM ngày 05/11/2026 nên mọi thay đổi đều đi qua changeset.
  Nếu hôm nào quên bật VPN, lần chạy sau tự bù các ngày bị lỡ (con trỏ nằm trong bảng `state`).
- **`replication`**: nếu devops bật replication (`state.txt` + `.osc.gz`) trên apidb, điền `replication_url`. Đây là cách đầy đủ nhất.
- **`pbf_dir`**: thư mục chứa file pbf hằng ngày có ngày trong tên (`vmap_20261203.osm.pbf`). Đồng thời dùng để backfill VMAP.

## Lịch sử VMAP (hoàn tác changeset)

File pbf chỉ là ảnh chụp, nên lịch sử VMAP được dựng lại bằng cách **hoàn tác** các changeset từ `vmap.history_start` (05/11/2026, ngày ngừng đồng bộ OSM) về sau, bắt đầu từ bản sao bất biến của file nền `data/vmap/base_snapshot.osm.pbf`:
đối tượng tạo mới thì xoá, đối tượng sửa/xoá thì khôi phục phiên bản trước lấy qua API (`/nodes?nodes=1v2,...`, gộp nhiều đối tượng một lần).
Mỗi ngày mất khoảng 3–4 phút, cả tháng khoảng 2 giờ; changeset và phiên bản cũ được cache tạm ở `data/vmap/hist/` (chỉ trong lúc dựng lịch sử; xong có thể xoá thư mục này) nên nếu bị ngắt thì chạy lại sẽ tiếp tục.

- Chạy tay: `python -m vmapgrowth backfill-vmap` (cần VPN). Xong thì cờ `vmap_hist_complete` được đặt, lần chạy hằng ngày không làm lại.
- Trước `history_start`, VMAP còn đồng bộ từ OSM nên được coi bằng OSM (`method = osm_synced`); tắt bằng `assume_osm_before_history: false`.
- Giới hạn: chỉ tính changeset đã đóng; thay đổi ghi thẳng vào DB không qua changeset sẽ không thấy.
- Đừng xoá `base_snapshot.osm.pbf`: file `vmap.osm.pbf` bị thay đổi dần mỗi ngày khi tool áp changeset.

## Lịch sử OSM (backfill)

ohsome API v2 cần key miễn phí (biến môi trường `OHSOME_API_KEY`): đăng ký ở https://account.heigit.org/signup.
Tổng cộng khoảng 760 request (22 metric × 34 tỉnh, cộng số cả nước), giới hạn 15 request/phút và **khoảng 250 request mỗi ngày**,
nên lấy đủ mất 3–4 ngày. Tool lấy số cả nước của mọi metric trước (để màn hình Vietnam đầy đủ sớm), rồi mới đến từng tỉnh.
Với `backfill.enabled: true` trong `config.yaml`, lần chạy hằng ngày tự tiếp tục chỗ dừng và dừng êm khi hết hạn mức; xong hẳn thì không gọi API nữa.
Tiến độ lưu theo từng request (bảng `state`), ngày kết thúc được ghim ở lần chạy đầu nên sang ngày mới không bị lấy lại.
Có thể chạy tay: `python -m vmapgrowth backfill-osm --start 2025-01-01 --interval P1W`.
Số liệu ohsome cắt hình học theo ranh giới tỉnh, còn tool gán cả way theo điểm giữa, nên số từng tỉnh có thể lệch nhẹ ở điểm nối. Cột `method` ghi rõ nguồn.

## Cấu trúc thư mục

```
config.yaml          cấu hình (đường dẫn tương đối tính từ thư mục này)
vmapgrowth/          mã nguồn (engine, pipeline, sync, conflate, vmap_history, server…)
web/index.html       dashboard
deploy/              script cài lịch tự chạy cho macOS
register_tasks.ps1   lịch tự chạy cho Windows
data/                (không có trong git) pbf, snapshots, DuckDB, log
```

## Định nghĩa metric

Xem `vmapgrowth/metrics_def.py` (chỉ dùng tag chuẩn OSM), hoặc rê chuột vào dấu `?` trên dashboard.
