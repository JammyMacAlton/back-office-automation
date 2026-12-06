# Install Windows Task Scheduler job: PC2 Sheet Refresh every 2 hours, Mon-Fri, 8:00 AM - 6:00 PM CT
# Run once as Owner on HUB-PC (elevated not required for current-user tasks).

$ErrorActionPreference = "Stop"
$BotRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$Bat = Join-Path $BotRoot "run_full.bat"
$TaskName = "PC2 Sheet Refresh Bot"
$Log = Join-Path $BotRoot "logs\scheduler_install.log"

if (-not (Test-Path $Bat)) { throw "Missing $Bat" }
New-Item -ItemType Directory -Force -Path (Join-Path $BotRoot "logs") | Out-Null

# Remove old task if present
schtasks /Query /TN $TaskName 2>$null | Out-Null
if ($LASTEXITCODE -eq 0) {
  schtasks /Delete /TN $TaskName /F | Out-Null
}

# Daily at 08:00, repeat every 120 minutes for 10 hours (covers 8,10,12,14,16) Mon-Fri via multiple weekly triggers is cleaner:
# Use one task with Weekly Mon-Fri start 08:00, repetition 2 hours, duration 10 hours.
$tr = "`"$Bat`""
# schtasks /Create weekly Mon-Fri
$create = @(
  "/Create",
  "/TN", $TaskName,
  "/TR", $tr,
  "/SC", "WEEKLY",
  "/D", "MON,TUE,WED,THU,FRI",
  "/ST", "08:00",
  "/RI", "120",
  "/DU", "10:00",
  "/RL", "LIMITED",
  "/F"
)
& schtasks @create
if ($LASTEXITCODE -ne 0) { throw "schtasks create failed: $LASTEXITCODE" }

$msg = "$(Get-Date -Format o) Installed '$TaskName' -> $Bat | Mon-Fri 08:00 CT every 2h for 10h (last start ~16:00)"
Add-Content -Path $Log -Value $msg
Write-Host $msg
Write-Host "Verify: schtasks /Query /TN `"$TaskName`" /V /FO LIST"
