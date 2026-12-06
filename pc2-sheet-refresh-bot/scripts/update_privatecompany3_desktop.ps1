$ErrorActionPreference = "Stop"
$exportPath = "C:\Users\<user>\Downloads\PRIVATECOMPANY3MasterAccountExport.xlsx"

# PC2_BOT_CSV_RESOLVE PRIVATECOMPANY3_XLSX
if ($env:PRIVATECOMPANY3_XLSX -and (Test-Path -LiteralPath $env:PRIVATECOMPANY3_XLSX)) {
  $exportPath = $env:PRIVATECOMPANY3_XLSX
  Write-Output "Using PRIVATECOMPANY3_XLSX=$exportPath"
} else {
  $dl = Split-Path -Parent $exportPath
  if (-not $dl) { $dl = "$env:USERPROFILE\Downloads" }
  $cands = @()
  foreach ($pat in @('PRIVATECOMPANY3MasterAccountExport*.xlsx', 'PRIVATECOMPANY3 Master Account Export*.xlsx')) {
    $cands += @(Get-ChildItem -LiteralPath $dl -Filter $pat -ErrorAction SilentlyContinue)
  }
  if ($cands.Count -gt 0) {
    $pick = $cands | Sort-Object LastWriteTime -Descending | Select-Object -First 1
    $exportPath = $pick.FullName
    Write-Output "Using newest $($pick.Name)"
  }
}
if (-not (Test-Path -LiteralPath $exportPath)) { throw "CSV/export not found: $exportPath" }
$targetPath = "C:\PC2 Workbook\Test PC2 COl Cron and Dialer for BOT.xlsx"
$logPath = "C:\Users\<user>\Downloads\privatecompany3_update_desktop_log.txt"
$summaryPath = "C:\Users\<user>\Downloads\privatecompany3_update_desktop_summary.json"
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
Wait-PC2ExcelReady -Label "PrivateCompany3 paste start" -LogPath $logPath
if (-not $script:PC2Gate.Ok) { Log "FAIL target workbook not open (Excel not ready after the READY gate timeout) - no second Excel started"; exit 2 }
$excel = $script:PC2Gate.Excel
Log "Attached to active Excel"
Invoke-ComRetry { $excel.DisplayAlerts = $false; $null } "DisplayAlerts"
Invoke-ComRetry { $excel.AskToUpdateLinks = $false; $null } "AskToUpdateLinks"
Invoke-ComRetry { $excel.ScreenUpdating = $false; $null } "ScreenUpdating"

$wb = $null
foreach ($w in @($excel.Workbooks)) {
  $fp = ""; try { $fp = [string]$w.FullName } catch {}
  $nm = ""; try { $nm = [string]$w.Name } catch {}
  Log ("Open: $nm | $fp")
  if ($nm -eq "Test PC2 COl Cron and Dialer for BOT.xlsx" -or $fp -like "*Test PC2 COl Cron and Dialer for BOT.xlsx") { $wb = $w }
}
if (-not $wb) { $wb = $script:PC2Gate.Workbook }
if (-not $wb) { throw "target workbook not open in the running Excel (will not open a second copy)" }
Log ("Using: $($wb.FullName)")
try { Invoke-ComRetry { $excel.EnableEvents = $false; $null } "EnableEvents" } catch { Log "EnableEvents skip: $_" }
try { Invoke-ComRetry { $excel.Calculation = -4135; $null } "CalcManual" } catch { Log "CalcManual skip: $_" }

$sheet = $null
foreach ($ws in @($wb.Worksheets)) {
  if ($ws.Name -match '(?i)^PrivateCompany3\s*BOB' -or $ws.Name -match '(?i)^PrivateCompany3BOB') { $sheet = $ws; break }
}
if (-not $sheet) { throw "PrivateCompany3BOB sheet not found" }
. (Join-Path $PSScriptRoot "pc2_filter_guard.ps1")
$null = Assert-PC2SheetUnfiltered -Sheet $sheet -LogFn ${function:Log}   # 2026-10-23 filter guard: clear filter or fail closed before any paste
$oldName = $sheet.Name
Log "Sheet=$oldName"

$oldLast = Invoke-ComRetry { $sheet.Cells.Item($sheet.Rows.Count, 1).End(-4162).Row } "OldLast"
if ($oldLast -lt 1) { $oldLast = 1 }
Log "Old last=$oldLast"

# Capture BS formula template from row 2
$bsTemplate = Invoke-ComRetry { [string]$sheet.Cells.Item(2,71).Formula } "BSFormula"  # BS = 71
Log "BS template=$bsTemplate"
if (-not ($bsTemplate -and $bsTemplate.StartsWith("="))) {
  # 2026-11-19 (Owner's 4:01 PM save): fallback = his current PrivateCompany3BOB BS2 (K blank OR "Y"; Delinquent / 0 Past Due).
  # Only used when BS2 has no formula; normally BS2 is read from the sheet above and kept as is.
  $bsTemplate = '=IF(AND(AQ2>0,OR(K2="",K2="Y"),BR2="Active",V2>0),"Delinquent",IF(AND(AQ2>0,OR(K2="",K2="Y"),BR2="Active",V2=0),"0 Past Due",""))'
  Log "WARN BS2 had no formula - using default BS template (Owner 11-19 form)"
}

Log "Opening export $exportPath"
$exp = Invoke-ComRetry { $excel.Workbooks.Open($exportPath, 0, $true) } "OpenExport"
$es = $exp.Worksheets.Item(1)
$expLast = Invoke-ComRetry { $es.Cells.Item($es.Rows.Count, 1).End(-4162).Row } "ExpLast"
$expCols = Invoke-ComRetry { $es.Cells.Item(1, $es.Columns.Count).End(-4159).Column } "ExpCols"
if ($expCols -gt 70) { $expCols = 70 }
Log "Export last=$expLast cols=$expCols"
if ($expLast -lt 1) { throw "Export empty" }

$newLast = $expLast
$clearTo = [Math]::Max($oldLast, $newLast)

# Clear A-BR only (cols 1-70)
Invoke-ComRetry {
  $sheet.Range($sheet.Cells.Item(1,1), $sheet.Cells.Item($clearTo,70)).ClearContents() | Out-Null
  return $null
} "ClearABR"
Log "Cleared A-BR"

# Copy values in chunks of rows to reduce COM rejects
$chunk = 2000
for ($start = 1; $start -le $newLast; $start += $chunk) {
  $end = [Math]::Min($start + $chunk - 1, $newLast)
  Invoke-ComRetry {
    $src = $es.Range($es.Cells.Item($start,1), $es.Cells.Item($end,$expCols))
    $vals = $src.Value2
    $dst = $sheet.Range($sheet.Cells.Item($start,1), $sheet.Cells.Item($end,$expCols))
    $dst.Value2 = $vals
    return $null
  } "Paste rows $start-$end"
  Log "Pasted rows $start-$end"
}

# Close export without saving
Invoke-ComRetry { $exp.Close($false); $null } "CloseExport"

# BS formulas + BT = PrivateCompany3 (AutoFill + array)
# (rewrite BS/BT more efficiently)
Invoke-ComRetry { $sheet.Cells.Item(2,71).Formula = $bsTemplate; $null } "BS2"
if ($newLast -ge 2) {
  Invoke-ComRetry {
    $src = $sheet.Cells.Item(2,71)
    $src.AutoFill($sheet.Range($sheet.Cells.Item(2,71), $sheet.Cells.Item($newLast,71)), 0) | Out-Null
    return $null
  } "AutoFillBS"
}
$btCount = $newLast - 1
if ($btCount -ge 1) {
  $btData = New-Object 'object[,]' $btCount, 1
  for ($i=0; $i -lt $btCount; $i++) { $btData[$i,0] = "PrivateCompany3" }
  Invoke-ComRetry {
    $rng = $sheet.Range($sheet.Cells.Item(2,72), $sheet.Cells.Item($newLast,72))
    $rng.Value2 = $btData
    return $null
  } "WriteBT"
}
if ($oldLast -gt $newLast) {
  Invoke-ComRetry {
    $sheet.Range($sheet.Cells.Item($newLast+1,71), $sheet.Cells.Item($oldLast,72)).ClearContents() | Out-Null
    return $null
  } "TrimBSBT"
}
Log "BS/BT done"

# Yellow on K (11) and AQ (43)
$yellow = 65535
Invoke-ComRetry {
  $sheet.Range($sheet.Cells.Item(1,11), $sheet.Cells.Item($newLast,11)).Interior.Color = $yellow
  $sheet.Range($sheet.Cells.Item(1,43), $sheet.Cells.Item($newLast,43)).Interior.Color = $yellow
  return $null
} "YellowKAQ"
Log "Yellow K/AQ applied"

$now = Get-Date
$h12 = $now.Hour % 12; if ($h12 -eq 0) { $h12 = 12 }
$ampm = if ($now.Hour -ge 12) { "pm" } else { "am" }
$stamp = "PrivateCompany3BOB {0}-{1} {2}-{3:D2}{4}" -f $now.Month, $now.Day, $h12, $now.Minute, $ampm
Wait-PC2ExcelReady -Label "PrivateCompany3 paste done, before rename" -LogPath $logPath
if (-not $script:PC2Gate.Ok) { throw "Excel not ready after paste (before rename)" }
try {
  Invoke-ComRetry { $sheet.Name = $stamp; $null } "Rename"
  Log "Renamed to $stamp"
} catch {
  Log "Rename failed: $_"
  $stamp = $oldName
}

Log "SKIP_CalcAuto (keep manual until final save)"
Invoke-ComRetry { $excel.EnableEvents = $true; $null } "EventsOn"
Invoke-ComRetry { $excel.ScreenUpdating = $true; $null } "SUOn"
Log "SKIP_SAVE (deferred to end)"
Log "NOT_SAVED (final Save deferred) $($wb.FullName)"
Log "DONE oldLast=$oldLast newLast=$newLast sheet=$stamp"

$summary = [ordered]@{
  workbook = [string]$wb.FullName
  oldSheetName = $oldName
  newSheetName = $stamp
  beginDate = "1/1/2020"
  endDate = "10/6/2026"
  oldLast = $oldLast
  newDataRows = ($newLast - 1)
  exportPath = $exportPath
}
($summary | ConvertTo-Json -Depth 5) | Set-Content $summaryPath -Encoding UTF8
Log "SUMMARY_WRITTEN"
