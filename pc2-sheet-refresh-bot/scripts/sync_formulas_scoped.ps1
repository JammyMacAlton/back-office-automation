# Refresh-sheet formula sync (skill: sync-test-pc2-formulas-to-data-rows).
# Scope: ONLY the six refresh sheets (prefix match). Drags existing row-2 formulas to the data's last row (col A) and trims below.
# Never copies dynamic-array / spill formula columns. Never writes value columns. Never Saves. Does not change Calculation mode.
$ErrorActionPreference = "Stop"
$logPath = "C:\Users\<user>\Downloads\sync_formulas_scoped_log.txt"
$summaryPath = "C:\Users\<user>\Downloads\sync_formulas_scoped_summary.json"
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

$RefreshSheets = [ordered]@{
  "BOB"             = '(?i)^BOB(\s|-|$)'
  "PrivateCompany3BOB"        = '(?i)^PrivateCompany3\s*BOB'
  "Inception Sales" = '(?i)^Inception\s*Sales'
  "PC2 Trans"        = '(?i)^PC2\s*Trans'
  "PrivateCompany8 Trans" = '(?i)^PrivateCompany8\s*Trans'
  "PC2 Schedule"     = '(?i)^PC2\s*Schedule'
  "PrivateCompany4 BOB"      = '(?i)^PrivateCompany4\s*BOB'
}

# READY gate (re-attach each try; waits while Excel is busy/calculating; fails only after the timeout)
. (Join-Path $PSScriptRoot "pc2_excel_gate.ps1")
. (Join-Path $PSScriptRoot "pc2_filter_guard.ps1")
Wait-PC2ExcelReady -Label "formula sync start" -LogPath $logPath
if (-not $script:PC2Gate.Ok) { Log "FAIL target workbook not open (Excel not ready after the READY gate timeout)"; exit 2 }
$excel = $script:PC2Gate.Excel
$wb = $script:PC2Gate.Workbook
Log "Attached. Using $($wb.Name) Calculation=$($excel.Calculation)"
Invoke-ComRetry { $excel.DisplayAlerts = $false; $null } "Alerts"
$summary = @()
$failed = $false

foreach ($ws in @($wb.Worksheets)) {
  $n = [string]$ws.Name
  $kind = $null
  foreach ($k in $RefreshSheets.Keys) { if ($n -match $RefreshSheets[$k]) { $kind = $k; break } }
  if (-not $kind) { continue }
  $res = [ordered]@{ sheet = $n; kind = $kind; cols = @() }
  try {
    $null = Assert-PC2SheetUnfiltered -Sheet $ws -LogFn ${function:Log}   # 2026-10-23 filter guard: clear filter or fail closed before any paste
    $dataCol = 1
    if ($kind -eq "PrivateCompany4 BOB") {
      $scanMax = [Math]::Min([int](Invoke-ComRetry { $ws.UsedRange.Column + $ws.UsedRange.Columns.Count - 1 } "$n-ScanMax"), 120)
      for ($sc = 1; $sc -le $scanMax; $sc++) {
        $sh = [string](Invoke-ComRetry { $ws.Cells.Item(1, $sc).Text } "$n-Hdr$sc")
        if (($sh -replace '\s+', ' ').Trim().ToLowerInvariant() -eq "seller name") { $dataCol = $sc; break }
      }
    }
    $dataLast = [int](Invoke-ComRetry { $ws.Cells.Item($ws.Rows.Count, $dataCol).End(-4162).Row } "$n-DataLast")
    $res.dataLast = $dataLast
    if ($dataLast -lt 2) { Log "$n : no data rows - skip"; $res.skipped = "no data"; $summary += ,$res; continue }
    $maxCol = [int](Invoke-ComRetry { $ws.UsedRange.Column + $ws.UsedRange.Columns.Count - 1 } "$n-UsedCols")
    $maxCol = [Math]::Min($maxCol, 120)
    for ($c = 1; $c -le $maxCol; $c++) {
      $cell = Invoke-ComRetry { $ws.Cells.Item(2, $c) } "$n-C2-$c"
      $hasF = [bool](Invoke-ComRetry { $cell.HasFormula } "$n-HasF$c")
      if (-not $hasF) { continue }
      if (Test-SpillFormulaCell $cell) { Log "$n : col $c is a dynamic-array/spill formula - NOT copied"; $res.cols += ,[ordered]@{col=$c; action="skip-spill"}; continue }
      $lastF = [int](Invoke-ComRetry { $ws.Cells.Item($ws.Rows.Count, $c).End(-4162).Row } "$n-LastF$c")
      $fCount = 0
      try { $fCount = [int](Invoke-ComRetry { $ws.Range($ws.Cells.Item(2,$c), $ws.Cells.Item($dataLast,$c)).SpecialCells(-4123).Count } "$n-FCount$c") } catch { $fCount = 0 }
      $action = "ok"
      if (-not ($lastF -eq $dataLast -and $fCount -eq ($dataLast - 1))) {
        if ($dataLast -gt 2) {
          Invoke-ComRetry { $ws.Cells.Item(2,$c).AutoFill($ws.Range($ws.Cells.Item(2,$c), $ws.Cells.Item($dataLast,$c)), 0) | Out-Null; $null } "$n-Fill$c"
        }
        $action = "filled"
      }
      $nowLast = [int](Invoke-ComRetry { $ws.Cells.Item($ws.Rows.Count, $c).End(-4162).Row } "$n-NowLast$c")
      if ($nowLast -gt $dataLast) {
        Invoke-ComRetry { $ws.Range($ws.Cells.Item($dataLast+1,$c), $ws.Cells.Item($nowLast,$c)).ClearContents() | Out-Null; $null } "$n-Trim$c"
        $action = if ($action -eq "filled") { "filled+trimmed" } else { "trimmed" }
      }
      if ($action -ne "ok") { Log "$n : col $c $action (formulas were to row $lastF, count $fCount; data to $dataLast)" }
      $res.cols += ,[ordered]@{ col = $c; action = $action; before = $lastF; after = $dataLast }
    }
    $changed = @($res.cols | Where-Object { $_.action -notin @("ok","skip-spill") }).Count
    Log "$n : dataLast=$dataLast formulaCols=$(@($res.cols).Count) changed=$changed"
  } catch {
    $failed = $true; $res.error = [string]$_; Log "$n : FAIL $_"
  }
  $summary += ,$res
}
($summary | ConvertTo-Json -Depth 6) | Set-Content $summaryPath -Encoding UTF8
Log "SKIP_SAVE (Save happens in final step)"
if ($failed) { Log "SYNC FAILED"; exit 1 }
Log "SYNC_DONE SUMMARY_WRITTEN"
