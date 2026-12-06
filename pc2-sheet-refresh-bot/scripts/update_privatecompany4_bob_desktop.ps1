$ErrorActionPreference = "Stop"
$exportPath = $env:PRIVATECOMPANY4_FILE
if (-not $exportPath) { $exportPath = "" }

# PC2_BOT_CSV_RESOLVE PRIVATECOMPANY4_FILE
if ($exportPath -and (Test-Path -LiteralPath $exportPath)) {
  Write-Output "Using PRIVATECOMPANY4_FILE=$exportPath"
} else {
  $dl = "$env:USERPROFILE\Downloads"
  $cands = @()
  foreach ($pat in @('PrivateCompany4_BOB_*.*', '*Delinquent*Account*Report*.*')) {
    $cands += @(Get-ChildItem -LiteralPath $dl -Filter $pat -ErrorAction SilentlyContinue | Where-Object { $_.Extension -in '.xlsx', '.xls', '.csv' -and $_.Name -notlike '*.rejected' })
  }
  if ($cands.Count -gt 0) {
    $pick = $cands | Sort-Object LastWriteTime -Descending | Select-Object -First 1
    $exportPath = $pick.FullName
    Write-Output "Using newest $($pick.Name)"
  }
}
if (-not $exportPath -or -not (Test-Path -LiteralPath $exportPath)) { throw "PrivateCompany4 export not found: $exportPath" }

$targetPath = if ($env:WORKBOOK_PATH) { $env:WORKBOOK_PATH } else { "C:\PC2 Workbook\Test PC2 COl Cron and Dialer for BOT.xlsx" }
$targetName = Split-Path -Leaf $targetPath
$outDir = if ($env:PRIVATECOMPANY4_WORKDIR -and (Test-Path -LiteralPath $env:PRIVATECOMPANY4_WORKDIR)) { $env:PRIVATECOMPANY4_WORKDIR } else { "C:\Users\<user>\Downloads" }
$logPath = Join-Path $outDir "privatecompany4_update_desktop_log.txt"
$summaryPath = if ($env:PRIVATECOMPANY4_SUMMARY) { $env:PRIVATECOMPANY4_SUMMARY } else { Join-Path $outDir "privatecompany4_update_desktop_summary.json" }

function Log($m) { $line = "$(Get-Date -Format o) $m"; Add-Content -Path $logPath -Value $line; Write-Output $line }
"" | Set-Content -Path $logPath -Encoding UTF8

function Test-ExcelBusy($err) {
  $msg = ""; $full = ""; $hr = 0
  try { $msg = [string]$err.Exception.Message } catch {}
  try { $full = [string]$err.Exception.ToString() } catch {}
  try { $hr = [int]$err.Exception.HResult } catch {}
  $all = "$msg`n$full`n$([string]$err)"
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

$DynRegex = '(?i)\b(FILTER|VSTACK|HSTACK|SORT|SORTBY|UNIQUE|SEQUENCE|RANDARRAY|TOCOL|TOROW|WRAPROWS|WRAPCOLS|CHOOSEROWS|CHOOSECOLS|TAKE|DROP|EXPAND|TEXTSPLIT|MAP|BYROW|BYCOL|SCAN|REDUCE|MAKEARRAY)\s*\('
function Test-SpillFormulaCell($cell) {
  try { if ([bool]$cell.HasSpill) { return $true } } catch {}
  try { $p = $cell.SpillParent; if ($null -ne $p) { return $true } } catch {}
  $f2 = ""; try { $f2 = [string]$cell.Formula2 } catch {}
  return ($f2 -match $DynRegex)
}

function Norm([string]$s) { return ($s -replace '\s+', ' ').Trim().ToLowerInvariant() }

$ok = $false
$errorMsg = $null
$oldName = $null
$stamp = $null
$oldLast = $null
$newLast = $null
$newCount = $null
$sellerCol = $null
$formulaCols = @()
$leftFormulaCols = @()
$unmappedValue = @()
$excel = $null
$wb = $null
$exp = $null

try {
  # READY gate: wait (re-attaching each try) until Excel is Ready, not calculating and Test PC2 is open.
  # Never starts a second Excel and never opens another copy of the workbook.
  . (Join-Path $PSScriptRoot "pc2_excel_gate.ps1")
  Wait-PC2ExcelReady -Label "PrivateCompany4 BOB paste start" -LogPath $logPath
  if (-not $script:PC2Gate.Ok) { Log "FAIL target workbook not open (Excel not ready after the READY gate timeout) - no second Excel started"; exit 2 }
  $excel = $script:PC2Gate.Excel
  Log "Attached to active Excel"

  Invoke-ComRetry { $excel.DisplayAlerts = $false; $null } "DisplayAlerts"
  Invoke-ComRetry { $excel.AskToUpdateLinks = $false; $null } "AskToUpdateLinks"
  Invoke-ComRetry { $excel.ScreenUpdating = $false; $null } "ScreenUpdating"

  foreach ($w in @($excel.Workbooks)) {
    $fp = ""; try { $fp = [string]$w.FullName } catch {}
    $nm = ""; try { $nm = [string]$w.Name } catch {}
    Log ("Open: $nm | $fp")
    if ($fp -eq $targetPath -or $nm -eq $targetName -or $fp -like "*$targetName") { $wb = $w }
  }
  if (-not $wb) { $wb = $script:PC2Gate.Workbook }
  if (-not $wb) { throw "target workbook not open in the running Excel (will not open a second copy)" }
  Log ("Using: $($wb.FullName)")

  try { Invoke-ComRetry { $excel.EnableEvents = $false; $null } "EnableEvents" } catch { Log "EnableEvents skip: $_" }
  try { Invoke-ComRetry { $excel.Calculation = -4135; $null } "CalcManual" } catch { Log "CalcManual skip: $_" }

  $sheet = $null
  foreach ($ws in @($wb.Worksheets)) {
    if ($ws.Name -match '(?i)^PrivateCompany4\s*BOB') { $sheet = $ws; break }
  }
  if (-not $sheet) { throw "PrivateCompany4 BOB sheet not found in $($wb.Name)" }

  . (Join-Path $PSScriptRoot "pc2_filter_guard.ps1")
  $null = Assert-PC2SheetUnfiltered -Sheet $sheet -LogFn ${function:Log}
  $oldName = $sheet.Name
  Log "Sheet=$oldName"

  # Scan across UsedRange (up to 120 cols) without assuming Seller Name is col 1,
  # and never breaking early on a blank column left of Seller Name.
  $usedEndCol = Invoke-ComRetry { [int]$sheet.UsedRange.Column + [int]$sheet.UsedRange.Columns.Count - 1 } "UsedEndCol"
  $hdrEndCol = Invoke-ComRetry { [int]$sheet.Cells.Item(1, $sheet.Columns.Count).End(-4159).Column } "HdrEndCol"
  $maxScan = [Math]::Min([Math]::Max($usedEndCol, $hdrEndCol), 120)
  if ($maxScan -lt 1) { throw "No PrivateCompany4 BOB columns found" }

  $headers = @{}
  for ($c = 1; $c -le $maxScan; $c++) {
    $h = Invoke-ComRetry { [string]$sheet.Cells.Item(1, $c).Text } "Hdr$c"
    $headers[$c] = $h
    if (-not $sellerCol -and (Norm $h) -eq "seller name") {
      $sellerCol = $c
    }
  }
  if (-not $sellerCol) { throw "Seller Name header not found on PrivateCompany4 BOB row 1 (scanned 1..$maxScan)" }
  Log "SellerCol=$sellerCol MaxScan=$maxScan"

  # Determine oldLast from Seller Name column (and max across existing cols so trims cover everything)
  $oldLast = Invoke-ComRetry { [int]$sheet.Cells.Item($sheet.Rows.Count, $sellerCol).End(-4162).Row } "OldLastSeller"
  if ($oldLast -lt 2) { $oldLast = 1 }
  Log "Old last (Seller Name col $sellerCol)=$oldLast"

  # Classify every column:
  # - Columns left of Seller Name ($c < $sellerCol): NEVER cleared or overwritten.
  #   If they contain a '=' formula (non-spill), include in $formulaCols for add/trim.
  # - Columns at/right of Seller Name ($c >= $sellerCol):
  #   If row 2 (or rows 2..50) has a '=' formula, include in $formulaCols (never overwritten by paste).
  #   Otherwise, if header is non-empty, include in $valueCols (must map to export header).
  $valueCols = @()
  $formulaTemplates = @{}
  for ($c = 1; $c -le $maxScan; $c++) {
    $h = $headers[$c]
    $cell2 = Invoke-ComRetry { $sheet.Cells.Item(2, $c) } "Cell2-$c"
    $f = Invoke-ComRetry { [string]$cell2.Formula } "F2-$c"
    if (-not ($f -and $f.StartsWith("="))) {
      for ($r = 2; $r -le [Math]::Min([Math]::Max($oldLast, 2), 50); $r++) {
        $fr = Invoke-ComRetry { [string]$sheet.Cells.Item($r, $c).Formula } "ScanF$c-$r"
        if ($fr -and $fr.StartsWith("=")) {
          # Re-anchor template reference if needed; only treat as template if row 2 had formula or row r>2 exists
          $f = $fr
          break
        }
      }
    }
    if ($f -and $f.StartsWith("=")) {
      if (Test-SpillFormulaCell $cell2) {
        Log "SPILL col ${c} ($h): skipped from add/trim"
      } else {
        $formulaCols += $c
        if ($c -lt $sellerCol) { $leftFormulaCols += $c }
        $f2only = Invoke-ComRetry { [string]$cell2.Formula } "F2Chk-$c"
        if ($f2only -and $f2only.StartsWith("=")) {
          $formulaTemplates[$c] = $f2only
        } else {
          $formulaTemplates[$c] = $f
        }
        Log "FORMULA col ${c} ($h): $($formulaTemplates[$c])"
      }
      continue
    }
    if ($c -lt $sellerCol) {
      Log "LEFT-OF-SELLER non-formula col ${c} ($h): preserved untouched"
      continue
    }
    if ($h -and $h.Trim() -ne "") {
      $valueCols += $c
    }
  }
  if ($valueCols.Count -lt 1) { throw "No PrivateCompany4 BOB value columns found at/right of Seller Name (col $sellerCol)" }
  Log "Classified valueCols=$($valueCols.Count) formulaCols=$($formulaCols.Count) leftFormulaCols=$($leftFormulaCols.Count)"

  # Open export read-only in the same Excel instance and map headers starting from Seller Name rightward.
  Log "Opening export $exportPath"
  $exp = Invoke-ComRetry { $excel.Workbooks.Open($exportPath, 0, $true) } "OpenExport"
  $es = Invoke-ComRetry { $exp.Worksheets.Item(1) } "ExpSheet"
  $expCols = Invoke-ComRetry { [int]$es.Cells.Item(1, $es.Columns.Count).End(-4159).Column } "ExpCols"

  $expIndex = @{}
  for ($ec = 1; $ec -le $expCols; $ec++) {
    $eh = Invoke-ComRetry { [string]$es.Cells.Item(1, $ec).Text } "ExpHdr$ec"
    if ($eh -and $eh.Trim() -ne "") {
      $ek = Norm $eh
      if (-not $expIndex.ContainsKey($ek)) { $expIndex[$ek] = $ec }
    }
  }
  $expSellerCol = if ($expIndex.ContainsKey("seller name")) { $expIndex["seller name"] } else { 1 }
  $expLast = Invoke-ComRetry { [int]$es.Cells.Item($es.Rows.Count, $expSellerCol).End(-4162).Row } "ExpLast"
  Log "Export last=$expLast cols=$expCols expSellerCol=$expSellerCol"
  if ($expLast -lt 2) { throw "PrivateCompany4 export has no data rows (last=$expLast) - nothing cleared" }

  $map = @{}
  foreach ($c in $valueCols) {
    $key = Norm $headers[$c]
    if ($expIndex.ContainsKey($key)) {
      $map[$c] = $expIndex[$key]
    } else {
      $unmappedValue += "${c}:$($headers[$c])"
    }
  }
  if ($unmappedValue.Count -gt 0) {
    throw ("Unmapped PrivateCompany4 BOB value column(s) not in export: " + ($unmappedValue -join " || ") + " - nothing cleared")
  }
  Log ("Mapped value columns: " + $map.Count)

  $newCount = $expLast - 1
  $newLast = $expLast
  $clearTo = [Math]::Max($oldLast, $newLast)

  # Keep row 1 headers intact! Clear only rows 2..$clearTo in mapped value columns (at/right of Seller Name).
  foreach ($c in $valueCols) {
    if ($clearTo -ge 2) {
      Invoke-ComRetry {
        $sheet.Range($sheet.Cells.Item(2, $c), $sheet.Cells.Item($clearTo, $c)).ClearContents() | Out-Null
        return $null
      } "ClearCol$c"
    }
  }
  Log "Cleared data rows 2..$clearTo (row 1 headers kept, cols < $sellerCol untouched)"

  # Paste rows 2..$newLast from export (skipping export row 1 header row).
  $chunkSize = 2000
  foreach ($c in $valueCols) {
    $srcCol = $map[$c]
    for ($r1 = 2; $r1 -le $newLast; $r1 += $chunkSize) {
      $r2 = [Math]::Min($r1 + $chunkSize - 1, $newLast)
      Invoke-ComRetry {
        $vals = $es.Range($es.Cells.Item($r1, $srcCol), $es.Cells.Item($r2, $srcCol)).Value2
        $sheet.Range($sheet.Cells.Item($r1, $c), $sheet.Cells.Item($r2, $c)).Value2 = $vals
        return $null
      } "WriteCol${c}_$r1-$r2"
    }
    Log "Wrote col $c ($($headers[$c])) <- export col $srcCol"
  }

  Invoke-ComRetry { $exp.Close($false); $null } "CloseExport"
  $exp = $null

  # Add or trim ALL formula columns (both left of Seller Name and right of data) to rows 2..$newLast.
  foreach ($c in $formulaCols) {
    $template = $formulaTemplates[$c]
    if (-not $template -or -not $template.StartsWith("=")) {
      Log "Skip formula col $c (no template)"
      continue
    }
    $curF2 = Invoke-ComRetry { [string]$sheet.Cells.Item(2, $c).Formula } "ChkF$c"
    if (-not ($curF2 -and $curF2.StartsWith("="))) {
      Invoke-ComRetry { $sheet.Cells.Item(2, $c).Formula = $template; $null } "RestoreF$c"
    }
    if ($newLast -gt 2) {
      Invoke-ComRetry {
        $src = $sheet.Cells.Item(2, $c)
        $src.AutoFill($sheet.Range($sheet.Cells.Item(2, $c), $sheet.Cells.Item($newLast, $c)), 0) | Out-Null
        return $null
      } "AutoFill$c"
    }
    $curFormulaLast = Invoke-ComRetry { [int]$sheet.Cells.Item($sheet.Rows.Count, $c).End(-4162).Row } "CurFLast$c"
    $trimEnd = [Math]::Max($oldLast, $curFormulaLast)
    if ($trimEnd -gt $newLast) {
      Invoke-ComRetry {
        $sheet.Range($sheet.Cells.Item($newLast + 1, $c), $sheet.Cells.Item($trimEnd, $c)).ClearContents() | Out-Null
        return $null
      } "TrimF$c"
    }
    Log "Filled formula col $c ($($headers[$c])) rows 2..$newLast (trimmed to $trimEnd)"
  }

  $now = Get-Date
  $h12 = $now.Hour % 12; if ($h12 -eq 0) { $h12 = 12 }
  $ampm = if ($now.Hour -ge 12) { "pm" } else { "am" }
  $stamp = "PrivateCompany4 BOB - {0}-{1} {2}-{3:D2}{4}" -f $now.Month, $now.Day, $h12, $now.Minute, $ampm
  Wait-PC2ExcelReady -Label "PrivateCompany4 BOB paste done, before rename" -LogPath $logPath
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
  Log "DONE newRows=$newCount newLast=$newLast oldLast=$oldLast sellerCol=$sellerCol sheet=$stamp"
  $ok = $true
} catch {
  $errorMsg = [string]$_
  Log "ERROR: $errorMsg"
  if ($exp) {
    try { $exp.Close($false) | Out-Null } catch {}
  }
  if ($excel) {
    try { Invoke-ComRetry { $excel.EnableEvents = $true; $null } "EventsOnErr" } catch {}
    try { Invoke-ComRetry { $excel.ScreenUpdating = $true; $null } "SUOnErr" } catch {}
  }
  throw
} finally {
  $summary = [ordered]@{
    ok = $ok
    error = $errorMsg
    workbook = if ($wb) { [string]$wb.FullName } else { $targetPath }
    oldSheetName = $oldName
    newSheetName = $stamp
    sellerCol = $sellerCol
    oldLast = $oldLast
    newLast = $newLast
    newDataRows = $newCount
    formulaCols = $formulaCols
    leftFormulaCols = $leftFormulaCols
    unmappedValueHeaders = $unmappedValue
    exportPath = $exportPath
  }
  ($summary | ConvertTo-Json -Depth 5) | Set-Content $summaryPath -Encoding UTF8
  Log "SUMMARY_WRITTEN $summaryPath"
}