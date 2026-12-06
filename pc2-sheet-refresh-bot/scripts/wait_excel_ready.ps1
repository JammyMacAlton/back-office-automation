# Standalone READY gate between pipeline steps. Read-only: attaches to the running Excel, never writes, saves,
# opens or Quits anything. Exit 0 = READY, 2 = not ready / workbook not found after the timeout.
$ErrorActionPreference = "Stop"
$logPath = "C:\Users\<user>\Downloads\wait_excel_ready_log.txt"
. (Join-Path $PSScriptRoot "pc2_excel_gate.ps1")
$label = if ($env:PC2_GATE_LABEL) { $env:PC2_GATE_LABEL } else { "between steps" }
Wait-PC2ExcelReady -Label $label -LogPath $logPath
if (-not $script:PC2Gate.Ok) { exit 2 }
exit 0
