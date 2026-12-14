#!/usr/bin/env bash
# Cài 2 launchd agent cho user hiện tại (không cần sudo):
#   vn.vmapgrowth.daily      15:30 mỗi ngày chạy `python -m vmapgrowth run`
#   vn.vmapgrowth.dashboard  bật dashboard http://127.0.0.1:8787 khi đăng nhập
# Dùng: bash deploy/install_macos.sh        (gỡ: bash deploy/install_macos.sh uninstall)
# LƯU Ý: đặt dự án NGOÀI ~/Documents, ~/Desktop, ~/Downloads (macOS chặn tiến trình nền đọc các thư mục này).
set -euo pipefail
DIR="$(cd "$(dirname "$0")/.." && pwd)"
PY="$DIR/.venv/bin/python"
L="$HOME/Library/LaunchAgents"
U="$(id -u)"

if [ "${1:-}" = "uninstall" ]; then
  for n in daily dashboard; do
    launchctl bootout "gui/$U/vn.vmapgrowth.$n" 2>/dev/null || true
    rm -f "$L/vn.vmapgrowth.$n.plist"
  done
  echo "Đã gỡ."; exit 0
fi

case "$DIR" in "$HOME/Documents"*|"$HOME/Desktop"*|"$HOME/Downloads"*)
  echo "Dự án đang ở thư mục macOS bảo vệ ($DIR). Hãy chuyển ra ngoài, vd ~/vmap_growth." >&2; exit 1;; esac
[ -x "$PY" ] || { echo "Chưa có $PY – tạo venv trước (xem README)." >&2; exit 1; }
mkdir -p "$L" "$DIR/data/logs"

# Nếu đã đặt OHSOME_API_KEY trong shell thì chép vào agent (launchd không thừa hưởng biến môi trường).
ENVBLOCK=""
if [ -n "${OHSOME_API_KEY:-}" ]; then
  ENVBLOCK="<key>EnvironmentVariables</key><dict><key>OHSOME_API_KEY</key><string>$OHSOME_API_KEY</string></dict>"
fi

cat > "$L/vn.vmapgrowth.daily.plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
<key>Label</key><string>vn.vmapgrowth.daily</string>
<key>ProgramArguments</key><array><string>/usr/bin/caffeinate</string><string>-i</string><string>$PY</string><string>-m</string><string>vmapgrowth</string><string>run</string></array>
<key>WorkingDirectory</key><string>$DIR</string>
<key>StartCalendarInterval</key><dict><key>Hour</key><integer>15</integer><key>Minute</key><integer>30</integer></dict>
$ENVBLOCK
<key>StandardOutPath</key><string>$DIR/data/logs/launchd_daily.log</string>
<key>StandardErrorPath</key><string>$DIR/data/logs/launchd_daily.log</string>
</dict></plist>
EOF

cat > "$L/vn.vmapgrowth.dashboard.plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
<key>Label</key><string>vn.vmapgrowth.dashboard</string>
<key>ProgramArguments</key><array><string>$PY</string><string>-m</string><string>vmapgrowth</string><string>serve</string></array>
<key>WorkingDirectory</key><string>$DIR</string>
<key>RunAtLoad</key><true/><key>KeepAlive</key><true/>
<key>StandardOutPath</key><string>$DIR/data/logs/launchd_dashboard.log</string>
<key>StandardErrorPath</key><string>$DIR/data/logs/launchd_dashboard.log</string>
</dict></plist>
EOF

for n in daily dashboard; do
  launchctl bootout "gui/$U/vn.vmapgrowth.$n" 2>/dev/null || true
  launchctl bootstrap "gui/$U" "$L/vn.vmapgrowth.$n.plist"
done
launchctl list | grep vmapgrowth || true
echo "Xong. Dashboard: http://127.0.0.1:8787 – log: $DIR/data/logs/launchd_*.log"
