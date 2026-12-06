$ErrorActionPreference = "Stop"
$csvPath = "C:\Users\<user>\Downloads\query_result_PC2_Trans_2026-10-07.csv"

# PC2_BOT_CSV_RESOLVE PC2TRANS_CSV
if ($env:PC2TRANS_CSV -and (Test-Path -LiteralPath $env:PC2TRANS_CSV)) {
  $csvPath = $env:PC2TRANS_CSV
  Write-Output "Using PC2TRANS_CSV=$csvPath"
} else {
  $dl = Split-Path -Parent $csvPath
  if (-not $dl) { $dl = "$env:USERPROFILE\Downloads" }
  $cands = @()
  foreach ($pat in @('query_result*PC2*Trans*.csv', '*PC2_Trans*.csv')) {
    $cands += @(Get-ChildItem -LiteralPath $dl -Filter $pat -ErrorAction SilentlyContinue)
  }
  if ($cands.Count -gt 0) {
    $pick = $cands | Sort-Object LastWriteTime -Descending | Select-Object -First 1
    $csvPath = $pick.FullName
    Write-Output "Using newest $($pick.Name)"
  }
}
if (-not (Test-Path -LiteralPath $csvPath)) { throw "CSV/export not found: $csvPath" }
$targetPath = "C:\PC2 Workbook\Test PC2 COl Cron and Dialer for BOT.xlsx"
$logPath = "C:\Users\<user>\Downloads\pc2_trans_update_log.txt"
$summaryPath = "C:\Users\<user>\Downloads\pc2_trans_update_summary.json"
function Log($m) { $line = "$(Get-Date -Format o) $m"; Add-Content -Path $logPath -Value $line; Write-Output $line }
"" | Set-Content -Path $logPath -Encoding UTF8

function Test-ExcelBusy($err) {
  $msg = ""
  $full = ""
  $hr = 0
  try { $msg = [string]$err.Exception.Message } catch {}
  try { $full = [string]$err.Exception.ToString() } catch {}
  try { $hr = [int]$err.Exception.HResult } catch {}
  $all = "$msg`n$full`n$([string]$err)"
  # 0x80010001 RPC_E_CALL_REJECTED, 0x8001010A RPC_E_SERVERCALL_RETRYLATER, 0x800AC472 VBA_E_IGNORE
  $busyHrs = @(-2147418111, -2147417850, -2146827282)
  if ($busyHrs -contains $hr) { return $true }
  return ($all -match 'RPC_E_CALL_REJECTED|RPC_E_SERVERCALL_RETRYLATER|Call was rejected|rejected by callee|0x80010001|0x8001010A|0x800AC472|application is busy|VBA_E_IGNORE|null-valued expression|InvokeMethodOnNull')
}

function Invoke-ComRetry([scriptblock]$Action, [string]$Label, [int]$MaxTries = 60) {
  for ($t = 1; $t -le $MaxTries; $t++) {
    try { $r = & $Action; return $r } catch {
      $hr = 0; try { $hr = [int]$_.Exception.HResult } catch {}
      if (-not (Test-ExcelBusy $_) -or $t -eq $MaxTries) {
        Log "COM FAIL on $Label try=$t/$MaxTries hr=$hr msg=$($_.Exception.Message)" | Out-Host
        throw
      }
      Log "BUSY retry $t/$MaxTries on $Label (hr=$hr)" | Out-Host
      Start-Sleep -Milliseconds (300 * [Math]::Min($t, 10))
    }
  }
}


# READY gate: wait (re-attaching each try) until Excel is Ready, not calculating and Test PC2 is open.
# Never starts a second Excel and never opens another copy of the workbook.
. (Join-Path $PSScriptRoot "pc2_excel_gate.ps1")
Wait-PC2ExcelReady -Label "PC2 Trans paste start" -LogPath $logPath
if (-not $script:PC2Gate.Ok) { Log "FAIL target workbook not open (Excel not ready after the READY gate timeout) - no second Excel started"; exit 2 }
$excel = $script:PC2Gate.Excel
Log "Attached to active Excel"

Invoke-ComRetry { $excel.DisplayAlerts = $false; $null } "DisplayAlerts"
Invoke-ComRetry { $excel.AskToUpdateLinks = $false; $null } "AskToUpdateLinks"
Invoke-ComRetry { $excel.ScreenUpdating = $false; $null } "ScreenUpdating"
Invoke-ComRetry { $excel.EnableEvents = $false; $null } "EnableEvents"
Invoke-ComRetry { $excel.Calculation = -4135; $null } "CalculationManual"  # xlCalculationManual

$wb = $null
foreach ($w in @($excel.Workbooks)) {
  $fp = ""; try { $fp = [string]$w.FullName } catch {}
  $nm = ""; try { $nm = [string]$w.Name } catch {}
  Log ("Open: $nm | $fp")
  if ($fp -eq $targetPath -or $nm -eq "Test PC2 COl Cron and Dialer for BOT.xlsx" -or $fp -like "*Test PC2 COl Cron and Dialer for BOT.xlsx") {
    $wb = $w
  }
}
if (-not $wb) { $wb = $script:PC2Gate.Workbook }
if (-not $wb) { throw "target workbook not open in the running Excel (will not open a second copy)" }
Log ("Using: $($wb.FullName)")

$sheet = $null
foreach ($ws in @($wb.Worksheets)) {
  if ($ws.Name -match '(?i)^pc2\s*trans') { $sheet = $ws; break }
}
if (-not $sheet) { throw "PC2 Trans sheet not found in $($wb.Name)" }
. (Join-Path $PSScriptRoot "pc2_filter_guard.ps1")
$null = Assert-PC2SheetUnfiltered -Sheet $sheet -LogFn ${function:Log}   # 2026-10-23 filter guard: clear filter or fail closed before any paste
$oldName = $sheet.Name
Log "Sheet=$oldName"

$oldLast = Invoke-ComRetry { $sheet.Cells.Item($sheet.Rows.Count, 1).End(-4162).Row } "OldLast"
if ($oldLast -lt 1) { $oldLast = 1 }
Log "Old last=$oldLast"

$formulaTemplates = @{}
foreach ($c in 12,13,14) {
  $f = Invoke-ComRetry { [string]$sheet.Cells.Item(2,$c).Formula } "ReadFormula$c"
  if (-not ($f -and $f.StartsWith("="))) {
    for ($r=2; $r -le [Math]::Min($oldLast, 50); $r++) {
      $f = Invoke-ComRetry { [string]$sheet.Cells.Item($r,$c).Formula } "ScanFormula$c-$r"
      if ($f -and $f.StartsWith("=")) { break }
    }
  }
  $formulaTemplates[$c] = $f
  Log "Formula template col ${c}: $f"
}

Log "Reading CSV..."
$csv = Import-Csv -Path $csvPath
$newCount = @($csv).Count
$csvHeaders = @($csv[0].PSObject.Properties.Name)
Log "CSV rows=$newCount headers=$($csvHeaders.Count)"
if ($csvHeaders.Count -lt 11) { throw "Expected at least 11 CSV columns, got $($csvHeaders.Count)" }

$newLast = 1 + $newCount
$chunkSize = 5000

# Clear A-K first (keep L-N)
$clearTo = [Math]::Max($oldLast, $newLast)
if ($clearTo -ge 2) {
  Invoke-ComRetry {
    $sheet.Range($sheet.Cells.Item(2,1), $sheet.Cells.Item($clearTo,11)).ClearContents() | Out-Null
    return $null
  } "ClearAK"
}
Log "Cleared A-K"

# Open CSV in Excel and copy A-K (avoids Object[,] Value2 cast issues)
Log "Opening CSV in Excel for paste..."
$csvWb = Invoke-ComRetry { $excel.Workbooks.Open($csvPath, 0, $true) } "OpenCSV"
Start-Sleep -Seconds 3
$csvSheet = Invoke-ComRetry { $csvWb.Sheets.Item(1) } "CsvSheet"
$csvLast = Invoke-ComRetry { $csvSheet.Cells.Item($csvSheet.Rows.Count, 1).End(-4162).Row } "CsvLast"
Log "CSV sheet last=$csvLast"
# Include header row 1 → paste at A1 covering A1:K(csvLast)
Invoke-ComRetry {
  $src = $csvSheet.Range($csvSheet.Cells.Item(1,1), $csvSheet.Cells.Item($csvLast,11))
  $src.Copy() | Out-Null
  return $null
} "CopyCSV"
Start-Sleep -Seconds 2
Invoke-ComRetry {
  $dest = $sheet.Range($sheet.Cells.Item(1,1), $sheet.Cells.Item($csvLast,11))
  $dest.PasteSpecial(-4163) | Out-Null  # xlPasteValues
  return $null
} "PasteValues"
try { Invoke-ComRetry { $excel.CutCopyMode = $false; $null } "CutCopyOff" } catch {}
Invoke-ComRetry { $csvWb.Close($false); $null } "CloseCSV"
Log "Pasted A-K from CSV workbook ($csvLast rows incl header)"
# Ensure newLast matches CSV data rows
$newCount = $csvLast - 1
$newLast = $csvLast

# Extend/trim L-N
foreach ($c in 12,13,14) {
  $template = $formulaTemplates[$c]
  if (-not $template -or -not $template.StartsWith("=")) {
    Log "Skip formula col $c (no template)"
    continue
  }
  Invoke-ComRetry { $sheet.Cells.Item(2,$c).Formula = $template; $null } "SetFormula$c"
  if ($newLast -ge 2) {
    Invoke-ComRetry {
      $src = $sheet.Cells.Item(2,$c)
      $src.AutoFill($sheet.Range($sheet.Cells.Item(2,$c), $sheet.Cells.Item($newLast,$c)), 0) | Out-Null
      return $null
    } "AutoFill$c"
  }
  if ($oldLast -gt $newLast) {
    Invoke-ComRetry {
      $sheet.Range($sheet.Cells.Item($newLast+1,$c), $sheet.Cells.Item($oldLast,$c)).ClearContents() | Out-Null
      return $null
    } "TrimFormula$c"
  }
  Log "Filled formula col $c"
}

$now = Get-Date
$h12 = $now.Hour % 12
if ($h12 -eq 0) { $h12 = 12 }
$ampm = if ($now.Hour -ge 12) { "pm" } else { "am" }
$stamp = "PC2 Trans {0}-{1} {2}-{3:D2}{4}" -f $now.Month, $now.Day, $h12, $now.Minute, $ampm
Wait-PC2ExcelReady -Label "PC2 Trans paste done, before rename" -LogPath $logPath
if (-not $script:PC2Gate.Ok) { throw "Excel not ready after paste (before rename)" }
try {
  Invoke-ComRetry { $sheet.Name = $stamp; $null } "Rename"
  Log "Renamed sheet to $stamp"
} catch {
  Log "Rename failed: $_"
  $stamp = $oldName
}

Log "SKIP_CalculationAuto (keep manual until final save)"
Invoke-ComRetry { $excel.EnableEvents = $true; $null } "EnableEventsOn"
Invoke-ComRetry { $excel.ScreenUpdating = $true; $null } "ScreenUpdatingOn"
Log "SKIP_SAVE (deferred to end)"
Log "NOT_SAVED (final Save deferred) $($wb.FullName)"
Log "DONE oldLast=$oldLast newDataRows=$newCount newLast=$newLast sheet=$stamp"

$ftJson = @{}
foreach ($k in @($formulaTemplates.Keys)) { $ftJson[[string]$k] = [string]$formulaTemplates[$k] }
$summary = [ordered]@{
  workbook = [string]$wb.FullName
  oldSheetName = $oldName
  newSheetName = $stamp
  oldLast = $oldLast
  newDataRows = $newCount
  formulaTemplates = $ftJson
  csvPath = $csvPath
}
($summary | ConvertTo-Json -Depth 5) | Set-Content $summaryPath -Encoding UTF8
Log "SUMMARY_WRITTEN"
