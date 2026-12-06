# PC2 Sheet Refresh Bot - shared Excel READY gate (dot-source this file; it defines functions only).
# Wait-PC2ExcelReady re-attaches with GetActiveObject on every try and waits until:
#   * the Test PC2 workbook (exact name, or $env:WORKBOOK_PATH leaf) is in Application.Workbooks
#   * Application.Ready = True
#   * CalculationState = xlDone (0); xlCalculating=1 always waits; xlPending (2) is accepted only while Calculation = manual
# and that state has held for PC2_READY_STABLE_SECONDS. Busy / disconnected / empty-Workbooks are all
# treated as "keep waiting" until PC2_READY_TIMEOUT_SECONDS (default 600). Never starts or opens a second
# Excel, never opens/saves/closes workbooks, never Quits Excel, never writes anything.
# Usage (at script level so the log lines reach stdout):
#   . (Join-Path $PSScriptRoot "pc2_excel_gate.ps1")
#   Wait-PC2ExcelReady -Label "my step start" -LogPath $logPath
#   if (-not $script:PC2Gate.Ok) { ...fail... }; $excel = $script:PC2Gate.Excel; $wb = $script:PC2Gate.Workbook

function Get-PC2IntEnv([string]$Name, [int]$Default) {
  $v = [Environment]::GetEnvironmentVariable($Name); $n = 0
  if ($v -and [int]::TryParse($v.Trim(), [ref]$n)) { return $n }
  return $Default
}
function Get-PC2TargetName {
  if ($env:WORKBOOK_PATH) { return (Split-Path -Leaf $env:WORKBOOK_PATH) }
  return "Test PC2 COl Cron and Dialer for BOT.xlsx"
}
function Wait-PC2ExcelReady {
  param([string]$Label = "gate", [string]$LogPath = "", [int]$TimeoutSeconds = 0, [int]$StableSeconds = -1)
  if ($TimeoutSeconds -le 0) { $TimeoutSeconds = Get-PC2IntEnv "PC2_READY_TIMEOUT_SECONDS" 600 }
  if ($StableSeconds -lt 0) { $StableSeconds = Get-PC2IntEnv "PC2_READY_STABLE_SECONDS" 3 }
  $want = Get-PC2TargetName
  $t0 = Get-Date; $deadline = $t0.AddSeconds($TimeoutSeconds); $lastNote = $t0; $stableSince = $null
  $script:PC2Gate = @{ Ok = $false; Excel = $null; Workbook = $null; Seconds = 0; Reason = ""; Label = $Label }
  $emit = {
    param($m)
    $line = "$(Get-Date -Format o) $m"
    if ($LogPath) { try { Add-Content -Path $LogPath -Value $line } catch {} }
    $line
  }
  $tries = 0
  while ($true) {
    $tries++
    $xl = $null; $wb = $null; $ready = $null; $state = $null; $calc = $null; $count = $null; $reason = ""
    try {
      $xl = [Runtime.InteropServices.Marshal]::GetActiveObject("Excel.Application")
      $count = [int]$xl.Workbooks.Count
      foreach ($w in @($xl.Workbooks)) { if ([string]$w.Name -eq $want) { $wb = $w; break } }
      $ready = [bool]$xl.Ready
      $state = [int]$xl.CalculationState
      $calc = [int]$xl.Calculation
      if ($count -le 0) { $reason = "Workbooks collection empty" }
      elseif (-not $wb) { $reason = "'$want' not among $count open workbook(s)" }
      elseif (-not $ready) { $reason = "Ready=False" }
      elseif ($state -eq 1) { $reason = "calculating (CalculationState=1 xlCalculating)" }
      elseif ($state -eq 2 -and $calc -ne -4135) { $reason = "calculation pending (CalculationState=2 xlPending, Calculation=$calc)" }
    } catch {
      $hr = 0; try { $hr = [int]$_.Exception.HResult } catch {}
      $msg = ""; try { $msg = ([string]$_.Exception.Message).Split("`n")[0] } catch {}
      $reason = ("COM busy/unavailable hr=0x{0:X8} {1}" -f $hr, $msg)
    }
    if ($reason -eq "") {
      if (-not $stableSince) { $stableSince = Get-Date }
      if (((Get-Date) - $stableSince).TotalSeconds -ge $StableSeconds) {
        $secs = [Math]::Round(((Get-Date) - $t0).TotalSeconds, 1)
        $script:PC2Gate = @{ Ok = $true; Excel = $xl; Workbook = $wb; Seconds = $secs; Reason = ""; Label = $Label }
        & $emit ("READY after {0}s ({1}) Ready=True CalculationState={2} Calculation={3} workbooks={4} tries={5}" -f $secs, $Label, $state, $calc, $count, $tries)
        return
      }
    } else {
      $stableSince = $null
    }
    if ((Get-Date) -gt $deadline) {
      $pids = ""; try { $pids = ((Get-Process EXCEL -ErrorAction SilentlyContinue | ForEach-Object { $_.Id }) -join ",") } catch {}
      $script:PC2Gate.Reason = $reason
      $script:PC2Gate.Seconds = [int]((Get-Date) - $t0).TotalSeconds
      & $emit ("FAIL NOT READY after {0}s ({1}): {2} (EXCEL pids: {3})" -f $TimeoutSeconds, $Label, $reason, $pids)
      return
    }
    if (((Get-Date) - $lastNote).TotalSeconds -ge 15) {
      $lastNote = Get-Date
      $pids = ""; try { $pids = ((Get-Process EXCEL -ErrorAction SilentlyContinue | ForEach-Object { $_.Id }) -join ",") } catch {}
      & $emit ("waiting for Excel ({0}): {1} - {2}s so far (EXCEL pids: {3})" -f $Label, $reason, [int]((Get-Date) - $t0).TotalSeconds, $pids)
    }
    Start-Sleep -Milliseconds 1000
  }
}
