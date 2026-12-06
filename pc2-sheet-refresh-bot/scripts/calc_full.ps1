# Turn Calculation to automatic and run a full recalculation (all open workbooks, per Excel). Never Saves.
$ErrorActionPreference = "Stop"
$logPath = "C:\Users\<user>\Downloads\calc_full_log.txt"
function Log($m) {
  $line = "$(Get-Date -Format o) $m"
  for ($t = 1; $t -le 8; $t++) {
    try { Add-Content -Path $logPath -Value $line -ErrorAction Stop; break }
    catch {
      if ($t -eq 8) { Write-Output "$(Get-Date -Format o) LOG_WRITE_FAIL try=$t/8: $($_.Exception.Message)" }
      else { Start-Sleep -Milliseconds (150 * $t) }
    }
  }
  Write-Output $line
}
"" | Set-Content -Path $logPath -Encoding UTF8
function Test-ExcelBusy($err) {
  $msg = ""; $full = ""; $hr = 0
  try { $msg = [string]$err.Exception.Message } catch {}
  try { $full = [string]$err.Exception.ToString() } catch {}
  try { $hr = [int]$err.Exception.HResult } catch {}
  $all = "$msg`n$full`n$([string]$err)"
  # 0x80010001 RPC_E_CALL_REJECTED, 0x8001010A RPC_E_SERVERCALL_RETRYLATER, 0x800AC472 VBA_E_IGNORE
  if (@(-2147418111, -2147417850, -2146827282) -contains $hr) { return $true }
  return ($all -match 'RPC_E_CALL_REJECTED|RPC_E_SERVERCALL_RETRYLATER|Call was rejected|rejected by callee|0x80010001|0x8001010A|0x800AC472|application is busy|VBA_E_IGNORE|null-valued expression|InvokeMethodOnNull')
}
function Invoke-ComRetry([scriptblock]$Action, [string]$Label, [int]$MaxTries = 60) {
  for ($t = 1; $t -le $MaxTries; $t++) {
    try { $r = & $Action; return $r } catch {
      $hr = 0; try { $hr = [int]$_.Exception.HResult } catch {}
      if (-not (Test-ExcelBusy $_) -or $t -eq $MaxTries) { Log "COM FAIL on $Label try=$t/$MaxTries hr=$hr msg=$($_.Exception.Message)"; throw }
      Log "BUSY retry $t/$MaxTries on $Label (hr=$hr)" | Out-Host
      Start-Sleep -Milliseconds (300 * [Math]::Min($t, 10))
    }
  }
}
$DynRegex = '(?i)\b(FILTER|VSTACK|HSTACK|SORT|SORTBY|UNIQUE|SEQUENCE|RANDARRAY|TOCOL|TOROW|WRAPROWS|WRAPCOLS|CHOOSEROWS|CHOOSECOLS|TAKE|DROP|EXPAND|TEXTSPLIT|MAP|BYROW|BYCOL|SCAN|REDUCE|MAKEARRAY)\s*\('
function Test-SpillFormulaCell($cell) {
  # True if the cell is a spill anchor, a spill child, or holds a dynamic-array formula. Such columns are never copied.
  try { if ([bool]$cell.HasSpill) { return $true } } catch {}
  try { $p = $cell.SpillParent; if ($null -ne $p) { return $true } } catch {}
  $f2 = ""; try { $f2 = [string]$cell.Formula2 } catch {}
  return ($f2 -match $DynRegex)
}
function Get-TargetWorkbook($excel) {
  $wantPath = $env:WORKBOOK_PATH
  $wantName = if ($wantPath) { Split-Path -Leaf $wantPath } else { "Test PC2 COl Cron and Dialer for BOT.xlsx" }
  foreach ($w in @($excel.Workbooks)) { if ([string]$w.Name -eq $wantName) { return $w } }
  return $null
}

# READY gate (re-attach each try; waits while Excel is busy/calculating; fails only after the timeout)
. (Join-Path $PSScriptRoot "pc2_excel_gate.ps1")
Wait-PC2ExcelReady -Label "calc_full start" -LogPath $logPath
if (-not $script:PC2Gate.Ok) { Log "FAIL target workbook not open (Excel not ready after the READY gate timeout)"; exit 2 }
$excel = $script:PC2Gate.Excel
$wb = $script:PC2Gate.Workbook
$t0 = Get-Date
Log "Calc start (was $($excel.Calculation))"
Invoke-ComRetry { $excel.Calculation = -4105; $null } "CalcAuto" 200
Invoke-ComRetry { $excel.CalculateFull(); $null } "CalculateFull" 400
for ($i = 0; $i -lt 1800; $i++) {
  $state = Invoke-ComRetry { [int]$excel.CalculationState } "CalcState" 200
  if ($state -eq 0) { break }   # xlDone
  if ($i % 15 -eq 0) { Log "waiting for calc (state=$state)" }
  Start-Sleep -Seconds 1
}
# Re-attach + wait for Ready / CalculationState=0 (the old RCW can return blanks right after CalculateFull)
Wait-PC2ExcelReady -Label "after CalculateFull" -LogPath $logPath
if (-not $script:PC2Gate.Ok) { Log "FAIL Excel not ready after CalculateFull"; exit 3 }
$excel = $script:PC2Gate.Excel
$calcNow = Invoke-ComRetry { [int]$excel.Calculation } "ReadCalculation" 200
$stateNow = Invoke-ComRetry { [int]$excel.CalculationState } "ReadCalcState" 200
Log "CALC_FULL_DONE Calculation=$calcNow state=$stateNow seconds=$([int]((Get-Date)-$t0).TotalSeconds)"
if ($calcNow -ne -4105) { Log "FAIL Calculation is $calcNow (expected automatic -4105)"; exit 3 }
