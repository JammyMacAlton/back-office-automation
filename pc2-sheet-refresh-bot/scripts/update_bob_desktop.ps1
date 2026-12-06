$ErrorActionPreference = "Stop"
$csvPath = "C:\Users\<user>\Downloads\query_result_PrivateCompany2_BOB_2026-10-07.csv"

# PC2_BOT_CSV_RESOLVE BOB_CSV
if ($env:BOB_CSV -and (Test-Path -LiteralPath $env:BOB_CSV)) {
  $csvPath = $env:BOB_CSV
  Write-Output "Using BOB_CSV=$csvPath"
} else {
  $dl = Split-Path -Parent $csvPath
  if (-not $dl) { $dl = "$env:USERPROFILE\Downloads" }
  $cands = @()
  foreach ($pat in @('query_result*PrivateCompany2*BOB*.csv', 'query_result*BOB*.csv')) {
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
$logPath = "C:\Users\<user>\Downloads\bob_update_desktop_log.txt"
$summaryPath = "C:\Users\<user>\Downloads\bob_update_desktop_summary.json"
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
Wait-PC2ExcelReady -Label "BOB paste start" -LogPath $logPath
if (-not $script:PC2Gate.Ok) { Log "FAIL target workbook not open (Excel not ready after the READY gate timeout) - no second Excel started"; exit 2 }
$excel = $script:PC2Gate.Excel
Log "Attached to active Excel"
Invoke-ComRetry { $excel.DisplayAlerts = $false; $null } "DisplayAlerts"
Invoke-ComRetry { $excel.AskToUpdateLinks = $false; $null } "AskToUpdateLinks"
Invoke-ComRetry { $excel.ScreenUpdating = $false; $null } "ScreenUpdating"

try {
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

$bob = $null
foreach ($ws in @($wb.Worksheets)) {
  if ($ws.Name -match '(?i)^BOB(\b|$)') { $bob = $ws; break }
  if ($ws.Name -match '(?i)^BOB\s*-') { $bob = $ws; break }
}
if (-not $bob) { throw "BOB sheet not found" }
. (Join-Path $PSScriptRoot "pc2_filter_guard.ps1")
$null = Assert-PC2SheetUnfiltered -Sheet $bob -LogFn ${function:Log}   # 2026-10-23 filter guard: clear filter or fail closed before any paste
$oldName = $bob.Name
Log "Sheet=$oldName"

# Avoid UsedRange (can hang on large BOB sheets); scan headers until blank
$headers = @{}
$formulaCols = @()
$valueCols = @()
$maxScan = 80
$usedCols = 0
for ($c=1; $c -le $maxScan; $c++) {
  $h = Invoke-ComRetry { [string]$bob.Cells.Item(1,$c).Text } "Hdr$c"
  if (-not $h -or $h.Trim() -eq "") { break }
  $usedCols = $c
  $headers[$c] = $h
  $f = Invoke-ComRetry { [string]$bob.Cells.Item(2,$c).Formula } "F2-$c"
  if ($f -and $f.StartsWith("=")) { $formulaCols += $c; Log "FORMULA col ${c} ($h): $f" }
  else { $valueCols += $c }
}
if ($usedCols -lt 1) { throw "No BOB headers found" }
Log "UsedCols=$usedCols (header scan)"
$oldLast = Invoke-ComRetry { $bob.Cells.Item($bob.Rows.Count, 1).End(-4162).Row } "OldLast"
if ($oldLast -lt 2) { $oldLast = 1 }
Log "Old last=$oldLast"

Log "Reading CSV..."
$csv = Import-Csv -Path $csvPath
$newCount = @($csv).Count
$csvHeaders = @($csv[0].PSObject.Properties.Name)
Log "CSV rows=$newCount"

function Norm($s) { return ([string]$s).Trim().ToLowerInvariant() }
$csvIndex = @{}
for ($i=0; $i -lt $csvHeaders.Count; $i++) { $csvIndex[(Norm $csvHeaders[$i])] = $csvHeaders[$i] }
$map = @{}
$unmappedValue = @()
foreach ($c in $valueCols) {
  $h = $headers[$c]
  $key = Norm $h
  if ($csvIndex.ContainsKey($key)) { $map[$c] = $csvIndex[$key] }
  else { $unmappedValue += "${c}:$h" }
}
Log ("Mapped: " + (($map.Keys | Sort-Object | ForEach-Object { "$_->$($map[$_])" }) -join ", "))

# Constant columns: not in the PrivateCompany6 CSV, same text on every row (like PrivateCompany3BOB BT = "PrivateCompany3").
# AX "PrivateCompany2" is what Fin Clean / PrivateCompany2 Check look up - if it is blank, PrivateCompany2 loans read as Inhouse.
$constByHeader = @{ "privatecompany2" = "PrivateCompany2" }
$constCols = @{}
$unmappedValue = @($unmappedValue | Where-Object {
  $hc = [int](($_ -split ':')[0]); $key = Norm $headers[$hc]
  if ($constByHeader.ContainsKey($key)) { $constCols[$hc] = $constByHeader[$key]; $false } else { $true }
})
if ($constCols.Count -gt 0) { Log ("Constant cols: " + (($constCols.Keys | Sort-Object | ForEach-Object { "${_}=$($constCols[$_])" }) -join ", ")) }
if ($unmappedValue.Count -gt 0) {
  # Never clear a column the CSV cannot refill - that silently wiped AX "PrivateCompany2" before.
  throw ("Unmapped BOB value column(s) not in the CSV and not a known constant: " + ($unmappedValue -join " || ") + " - nothing cleared")
}

$newLast = 1 + $newCount
$chunkSize = 5000

foreach ($c in $valueCols) {
  if ($oldLast -ge 2) {
    $clearTo = [Math]::Max($oldLast, $newLast)
    Invoke-ComRetry {
      $bob.Range($bob.Cells.Item(2,$c), $bob.Cells.Item($clearTo,$c)).ClearContents() | Out-Null
      return $null
    } "Clear$col $c"
  }
}
Log "Cleared values"

foreach ($c in $valueCols) {
  if (-not $map.ContainsKey($c)) { continue }
  $prop = $map[$c]
  for ($start=0; $start -lt $newCount; $start += $chunkSize) {
    $len = [Math]::Min($chunkSize, $newCount - $start)
    $colData = New-Object 'object[,]' $len, 1
    for ($i=0; $i -lt $len; $i++) {
      $v = $csv[$start + $i].$prop
      if ($null -eq $v -or $v -eq "") { $colData[$i,0] = $null } else { $colData[$i,0] = [string]$v }
    }
    $r1 = 2 + $start; $r2 = $r1 + $len - 1
    Invoke-ComRetry {
      $rng = $bob.Range($bob.Cells.Item($r1,$c), $bob.Cells.Item($r2,$c))
      $rng.Value2 = $colData
      return $null
    } "Write $c $r1-$r2"
  }
  Log "Wrote col $c ($prop)"
}

foreach ($c in $constCols.Keys) {
  $val = $constCols[$c]
  for ($start=0; $start -lt $newCount; $start += $chunkSize) {
    $len = [Math]::Min($chunkSize, $newCount - $start)
    $colData = New-Object 'object[,]' $len, 1
    for ($i=0; $i -lt $len; $i++) { $colData[$i,0] = $val }
    $r1 = 2 + $start; $r2 = $r1 + $len - 1
    Invoke-ComRetry {
      $bob.Range($bob.Cells.Item($r1,$c), $bob.Cells.Item($r2,$c)).Value2 = $colData
      return $null
    } "Const $c $r1-$r2"
  }
  Log "PrivateCompany2 constant filled col $c ($($headers[$c])) = '$val' rows 2-$newLast"
}

foreach ($c in $formulaCols) {
  $template = Invoke-ComRetry { [string]$bob.Cells.Item(2,$c).Formula } "ReadF$c"
  if (-not $template -or -not $template.StartsWith("=")) {
    for ($r=2; $r -le [Math]::Min($oldLast, 50); $r++) {
      $f = Invoke-ComRetry { [string]$bob.Cells.Item($r,$c).Formula } "ScanF$c-$r"
      if ($f -and $f.StartsWith("=")) { $template = $f; Invoke-ComRetry { $bob.Cells.Item(2,$c).Formula = $f; $null } "SetF2$c"; break }
    }
  }
  if (-not $template -or -not $template.StartsWith("=")) { Log "Skip formula $c"; continue }
  if (-not ((Invoke-ComRetry { [string]$bob.Cells.Item(2,$c).Formula } "ChkF$c").StartsWith("="))) {
    Invoke-ComRetry { $bob.Cells.Item(2,$c).Formula = $template; $null } "RestoreF$c"
  }
  if ($newLast -ge 2) {
    Invoke-ComRetry {
      $src = $bob.Cells.Item(2,$c)
      $src.AutoFill($bob.Range($bob.Cells.Item(2,$c), $bob.Cells.Item($newLast,$c)), 0) | Out-Null
      return $null
    } "AutoFill$c"
  }
  if ($oldLast -gt $newLast) {
    Invoke-ComRetry {
      $bob.Range($bob.Cells.Item($newLast+1,$c), $bob.Cells.Item($oldLast,$c)).ClearContents() | Out-Null
      return $null
    } "TrimF$c"
  }
  Log "Filled formula $c"
}

# stamp BOB tab like other sheets
$now = Get-Date
$h12 = $now.Hour % 12; if ($h12 -eq 0) { $h12 = 12 }
$ampm = if ($now.Hour -ge 12) { "pm" } else { "am" }
$stamp = "BOB - {0}-{1} {2}-{3:D2}{4}" -f $now.Month, $now.Day, $h12, $now.Minute, $ampm
Wait-PC2ExcelReady -Label "BOB paste done, before rename" -LogPath $logPath
if (-not $script:PC2Gate.Ok) { throw "Excel not ready after paste (before rename)" }
try { Invoke-ComRetry { $bob.Name = $stamp; $null } "Rename"; Log "Renamed to $stamp" } catch { Log "Rename failed: $_"; $stamp = $oldName }

Log "SKIP_CalcAuto (keep manual until final save)"
Invoke-ComRetry { $excel.EnableEvents = $true; $null } "EventsOn"
Invoke-ComRetry { $excel.ScreenUpdating = $true; $null } "SUOn"
Log "SKIP_SAVE (deferred to end)"
Log "NOT_SAVED (final Save deferred) $($wb.FullName)"
Log "DONE newRows=$newCount newLast=$newLast oldLast=$oldLast sheet=$stamp"

$summary = [ordered]@{
  workbook = [string]$wb.FullName
  oldSheetName = $oldName
  newSheetName = $stamp
  oldLast = $oldLast
  newDataRows = $newCount
  formulaCols = $formulaCols
  unmappedValueHeaders = $unmappedValue
  csvPath = $csvPath
}
($summary | ConvertTo-Json -Depth 5) | Set-Content $summaryPath -Encoding UTF8
Log "SUMMARY_WRITTEN"
} catch {
  $em = [string]$_
  try { Log "FATAL: $em" } catch { Write-Output "FATAL: $em" }
  try { Log "FATAL type=$($_.Exception.GetType().FullName) hr=$([int]$_.Exception.HResult) msg=$($_.Exception.Message)" } catch {}
  try {
    if ($excel) {
      Invoke-ComRetry { $excel.EnableEvents = $true; $null } "EventsOnErr"
      Invoke-ComRetry { $excel.ScreenUpdating = $true; $null } "SUOnErr"
    }
  } catch {}
  throw
}
