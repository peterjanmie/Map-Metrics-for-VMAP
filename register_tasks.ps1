# Đăng ký 2 tác vụ Windows Task Scheduler cho user hiện tại (không cần quyền admin):
#   VmapGrowth Daily      – 15:30 mỗi ngày cập nhật dữ liệu (máy tắt lúc 15:30 thì chạy bù khi bật lại)
#   VmapGrowth Dashboard  – khi đăng nhập Windows, chạy ngầm server dashboard http://127.0.0.1:8787
# Gỡ: Unregister-ScheduledTask -TaskName "VmapGrowth Daily","VmapGrowth Dashboard" -Confirm:$false
$dir = Split-Path -Parent $MyInvocation.MyCommand.Path
$py  = (Get-Command python).Source
$pyw = Join-Path (Split-Path $py) "pythonw.exe"

$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
            -ExecutionTimeLimit (New-TimeSpan -Hours 6) -MultipleInstances IgnoreNew

$daily = New-ScheduledTaskAction -Execute "$dir\run_daily.bat" -WorkingDirectory $dir
Register-ScheduledTask -TaskName "VmapGrowth Daily" -Action $daily -Settings $settings -Force `
  -Trigger (New-ScheduledTaskTrigger -Daily -At 15:30) -Description "Vmap Growth: cập nhật OSM/VMAP bằng diff và tính metric" | Out-Null

$srv = New-ScheduledTaskAction -Execute $pyw -Argument "-m vmapgrowth serve" -WorkingDirectory $dir
$srvSettings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit 0 -MultipleInstances IgnoreNew
Register-ScheduledTask -TaskName "VmapGrowth Dashboard" -Action $srv -Settings $srvSettings -Force `
  -Trigger (New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME) -Description "Vmap Growth dashboard http://127.0.0.1:8787" | Out-Null

Get-ScheduledTask -TaskName "VmapGrowth*" | Select-Object TaskName, State

