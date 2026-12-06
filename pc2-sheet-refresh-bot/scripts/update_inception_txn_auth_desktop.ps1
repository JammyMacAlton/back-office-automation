# PC2 Sheet Refresh Bot - Inception Transaction Auth daily rolling update (added 2026-10-14)
# Source: PrivateCompany1 CRM Sales > Policies > Finance Pmts only, window StartDate=yesterday .. EndDate=today.
# Logic (Owner): delete every row whose PaymentDate (col E) falls in the window, append the fresh
# export (A-P values) at the bottom, extend formula col Q ("Quote ID"). Older rows untouched.
# Env:
#   ITA_CSV        Finance Pmts CSV (required)
#   ITA_START      yyyy-MM-dd window start (required)   ITA_END  yyyy-MM-dd window end (required)
#   ITA_TEST_COPY  optional: path of a COPY workbook -> opened in a SEPARATE hidden Excel, saved, closed.
#                  When blank the script attaches to the running Excel via the READY gate (pipeline mode,
#                  no Save - final Save is deferred to final_save like every other step).
$ErrorActionPreference = "Stop"
$csvPath = $env:ITA_CSV
$start = [datetime]::ParseExact($env:ITA_START, 'yyyy-MM-dd', $null)
$end = [datetime]::ParseExact($env:ITA_END, 'yyyy-MM-dd', $null)
$testCopy = $env:ITA_TEST_COPY
$dl = "$env:USERPROFILE\Downloads"
$logPath = Join-Path $dl "inception_txn_auth_update_log.txt"
$summaryPath = Join-Path $dl "inception_txn_auth_update_summary.json"
$valueCols = 16; $dateCol = 5; $formulaCol = 17
$sheetRegex = '(?i)^Inception\s*Transaction\s*Auth'

function Log($m, $c = 'Gray') { $line = "$(Get-Date -Format o) $m"; Add-Content -Path $logPath -Value $line; Write-Host $line -ForegroundColor $c }
"" | Set-Content -Path $logPath -Encoding UTF8
Write-Host "==== Inception Transaction Auth update  window $($start.ToString('M/d/yyyy')) - $($end.ToString('M/d/yyyy')) ====" -ForegroundColor Cyan

function Retry([scriptblock]$a, [string]$label, [int]$max = 60) {
  for ($t = 1; $t -le $max; $t++) {
    try { return (& $a) } catch {
      $m = [string]$_.Exception.ToString()
      if ($t -eq $max -or $m -notmatch 'RPC_E_CALL_REJECTED|RETRYLATER|0x80010001|0x8001010A|0x800AC472|rejected by callee') { Log "COM FAIL $label : $($_.Exception.Message)" Red; throw }
      Log "BUSY retry $t on $label" Yellow; Start-Sleep -Milliseconds (300 * [Math]::Min($t, 10))
    }
  }
}
$startSer = $start.ToOADate(); $endSer = $end.ToOADate()
function DateKey($v) {
  if ($null -eq $v) { return $null }
  if ($v -is [double]) { return [Math]::Floor($v) }
  $s = ([string]$v).Trim().Split(' ')[0]; $d = [datetime]::MinValue
  if ([datetime]::TryParse($s, [ref]$d)) { return $d.ToOADate() }
  return $null
}


# ---- sort A:P oldest->newest by PaymentDate (E), header kept; then re-fill Q from the row-2 template
function Sort-ITA($sheet, $excel, $last, $qf) {
  # text dates in E -> real dates (so the sort is chronological, not alphabetical)
  $conv = 0
  for ($lo = 2; $lo -le $last; $lo += 50000) {
    $hi = [Math]::Min($last, $lo + 49999)
    $rng = $sheet.Range($sheet.Cells.Item($lo, $dateCol), $sheet.Cells.Item($hi, $dateCol)); $v = $rng.Value2
    for ($i = 1; $i -le ($hi - $lo + 1); $i++) {
      $x = $v[$i, 1]
      if ($null -ne $x -and -not ($x -is [double])) { $k = DateKey $x; if ($null -ne $k) { $sheet.Cells.Item($lo + $i - 1, $dateCol).Value2 = [double]$k; $conv++ } }
    }
  }
  Log "Text PaymentDates converted to dates: $conv" Yellow
  $data = $sheet.Range($sheet.Cells.Item(1, 1), $sheet.Cells.Item($last, $valueCols))
  $key = $sheet.Range($sheet.Cells.Item(2, $dateCol), $sheet.Cells.Item($last, $dateCol))
  $sheet.Sort.SortFields.Clear()
  [void]$sheet.Sort.SortFields.Add($key, 0, 1)   # xlSortOnValues, xlAscending
  $sheet.Sort.SetRange($data); $sheet.Sort.Header = 1; $sheet.Sort.MatchCase = $false; $sheet.Sort.Orientation = 1
  $sheet.Sort.Apply()
  $sheet.Sort.SortFields.Clear()
  Log "Sorted A1:P$last by PaymentDate ascending (stable: same-date rows keep their order)" Green
  # Q: rewrite row-2 template and fill to last row (row-relative refs stay correct)
  $sheet.Cells.Item(2, $formulaCol).Formula = $qf
  [void]$sheet.Cells.Item(2, $formulaCol).AutoFill($sheet.Range($sheet.Cells.Item(2, $formulaCol), $sheet.Cells.Item($last, $formulaCol)), 0)
  # verify monotonic + no text/blank dates
  $prev = -1e9; $bad = 0; $nonDate = 0; $first = $null; $lastD = $null
  for ($lo = 2; $lo -le $last; $lo += 50000) {
    $hi = [Math]::Min($last, $lo + 49999)
    $v = $sheet.Range($sheet.Cells.Item($lo, $dateCol), $sheet.Cells.Item($hi, $dateCol)).Value2
    for ($i = 1; $i -le ($hi - $lo + 1); $i++) {
      $x = $v[$i, 1]
      if (-not ($x -is [double])) { $nonDate++; continue }
      if ($null -eq $first) { $first = $x }
      if ($x -lt $prev) { $bad++ }
      $prev = $x; $lastD = $x
    }
  }
  $qLast = $sheet.Cells.Item($sheet.Rows.Count, $formulaCol).End(-4162).Row
  $qEnd = [string]$sheet.Cells.Item($last, $formulaCol).Formula
  $res = [ordered]@{ textConverted = $conv; outOfOrder = $bad; nonDateCells = $nonDate
    firstDate = [datetime]::FromOADate($first).ToString('yyyy-MM-dd HH:mm'); lastDate = [datetime]::FromOADate($lastD).ToString('yyyy-MM-dd HH:mm')
    qLast = $qLast; qLastFormula = $qEnd; qRow2 = [string]$sheet.Cells.Item(2, $formulaCol).Formula }
  Log ("Sort check: first {0}  last {1}  out-of-order {2}  non-date {3}  Q to row {4}" -f $res.firstDate, $res.lastDate, $bad, $nonDate, $qLast) $(if ($bad -or $qLast -ne $last) { 'Red' } else { 'Green' })
  if ($bad -gt 0) { throw "PaymentDate not chronological after sort ($bad out of order) - NOT saving" }
  if ($qLast -ne $last -or $qEnd -notmatch "A$last\)$") { throw "Q not filled to row $last after sort - NOT saving" }
  return $res
}

$sum = [ordered]@{ ok = $false; error = $null; csv = $csvPath; start = $env:ITA_START; end = $env:ITA_END; testCopy = $testCopy }
$excel = $null; $wb = $null; $ownExcel = $false
try {
  if (-not (Test-Path -LiteralPath $csvPath)) { throw "CSV not found: $csvPath" }
  if ($testCopy) {
    Log "TEST mode: separate hidden Excel on COPY $testCopy" Magenta
    $excel = New-Object -ComObject Excel.Application; $ownExcel = $true
    $excel.Visible = $false; $excel.DisplayAlerts = $false; $excel.AskToUpdateLinks = $false; $excel.EnableEvents = $false
    $wb = $excel.Workbooks.Open($testCopy, 0, $false)
    $excel.ScreenUpdating = $false; $excel.Calculation = -4135
  } else {
    . (Join-Path $PSScriptRoot "pc2_excel_gate.ps1")
    Wait-PC2ExcelReady -Label "Inception Txn Auth start" -LogPath $logPath
    if (-not $script:PC2Gate.Ok) { Log "FAIL Excel not ready / Test PC2 not open" Red; exit 2 }
    $excel = $script:PC2Gate.Excel; $wb = $script:PC2Gate.Workbook
    Retry { $excel.ScreenUpdating = $false; $excel.EnableEvents = $false; $excel.Calculation = -4135; $null } "prep"
  }
  $sheet = $null
  foreach ($ws in @($wb.Worksheets)) { if ($ws.Name -match $sheetRegex) { $sheet = $ws; break } }
  if (-not $sheet) { throw "Inception Transaction Auth sheet not found" }
  . (Join-Path $PSScriptRoot "pc2_filter_guard.ps1")
  $null = Assert-PC2SheetUnfiltered -Sheet $sheet -LogFn ${function:Log}   # 2026-10-23 filter guard: clear filter or fail closed before any paste
  $hdr = [string](Retry { $sheet.Cells.Item(1, $dateCol).Text } "hdr")
  if ($hdr -ne 'PaymentDate') { throw "col E header is '$hdr', expected PaymentDate" }
  $qf = [string](Retry { $sheet.Cells.Item(2, $formulaCol).Formula } "qf")
  if (-not $qf.StartsWith('=')) { throw "col Q row 2 is not a formula" }
  $oldLast = Retry { $sheet.Cells.Item($sheet.Rows.Count, 1).End(-4162).Row } "oldLast"
  Log "Sheet '$($sheet.Name)' rows before: last row $oldLast ($($oldLast-1) data rows)" Green

  if ($env:ITA_SORT_ONLY -eq '1') {
    Log "SORT-ONLY test (no delete/append)" Magenta
    $sum.oldLast = $oldLast; $sum.newLast = $oldLast
    $sum.sort = Sort-ITA $sheet $excel $oldLast $qf
  } else {
  # ---- find rows in window (scan up from the bottom in 25k chunks until a whole chunk has none)
  $hits = New-Object System.Collections.Generic.List[int]; $perDate = @{}
  $chunk = 25000; $hi = $oldLast
  while ($hi -ge 2) {
    $lo = [Math]::Max(2, $hi - $chunk + 1)
    # NOTE: read Value2 directly - returning a 2-D array through Retry/& unrolls it to 1-D.
    $vals = $null
    for ($t = 1; $t -le 30 -and $null -eq $vals; $t++) { try { $vals = $sheet.Range($sheet.Cells.Item($lo, $dateCol), $sheet.Cells.Item($hi, $dateCol)).Value2 } catch { Log "BUSY retry $t on scan$lo" Yellow; Start-Sleep -Milliseconds 500 } }
    if ($null -eq $vals) { throw "could not read PaymentDate rows $lo..$hi" }
    $found = 0
    for ($i = 1; $i -le ($hi - $lo + 1); $i++) {
      $v = if ($vals -is [Array]) { $vals[$i, 1] } else { $vals }
      $k = DateKey $v
      if ($null -ne $k -and $k -ge $startSer -and $k -le $endSer) {
        $hits.Add($lo + $i - 1); $found++
        $dk = [datetime]::FromOADate($k).ToString('yyyy-MM-dd'); $perDate[$dk] = 1 + [int]$perDate[$dk]
      }
    }
    if ($found -eq 0) { break }
    $hi = $lo - 1
  }
  $sum.deletedPerDate = $perDate; $sum.deleted = $hits.Count
  Log ("Rows in window to delete: {0}  {1}" -f $hits.Count, (($perDate.GetEnumerator() | sort Name | % { "$($_.Name)=$($_.Value)" }) -join ' ')) Yellow

  # ---- delete (contiguous runs, bottom-up, A:Q shift up)
  $rows = @($hits | Sort-Object -Descending)
  $i = 0; $runs = 0
  while ($i -lt $rows.Count) {
    $top = $rows[$i]; $bot = $top
    while ($i + 1 -lt $rows.Count -and $rows[$i + 1] -eq $top - 1) { $i++; $top = $rows[$i] }
    Retry { $sheet.Range($sheet.Cells.Item($top, 1), $sheet.Cells.Item($bot, $formulaCol)).Delete(-4162) | Out-Null; $null } "del$top"
    $runs++; $i++
  }
  $afterDel = Retry { $sheet.Cells.Item($sheet.Rows.Count, 1).End(-4162).Row } "afterDel"
  Log "Deleted $($hits.Count) rows in $runs block(s); last row now $afterDel" Yellow

  # ---- append CSV values
  $csvWb = Retry { $excel.Workbooks.Open($csvPath, 0, $true) } "openCsv"
  $cs = $csvWb.Sheets.Item(1)
  $csvLast = Retry { $cs.Cells.Item($cs.Rows.Count, 1).End(-4162).Row } "csvLast"
  $h = @(1..$valueCols | % { [string]$cs.Cells.Item(1, $_).Text })
  $sh = @(1..$valueCols | % { [string]$sheet.Cells.Item(1, $_).Text })
  if (($h -join '|') -ne ($sh -join '|')) { $csvWb.Close($false); throw "CSV header mismatch: $($h -join ',')" }
  $added = $csvLast - 1
  $addedPerDate = @{}
  if ($added -gt 0) {
    $cv = $cs.Range($cs.Cells.Item(2, $dateCol), $cs.Cells.Item($csvLast, $dateCol)).Value2
    for ($r = 1; $r -le $added; $r++) {
      $v = if ($cv -is [Array]) { $cv[$r, 1] } else { $cv }; $k = DateKey $v
      $dk = if ($null -ne $k) { [datetime]::FromOADate($k).ToString('yyyy-MM-dd') } else { 'unparsed' }
      if ($null -eq $k -or $k -lt $startSer -or $k -gt $endSer) { $csvWb.Close($false); throw "CSV row $($r+1) PaymentDate '$v' outside window" }
      $addedPerDate[$dk] = 1 + [int]$addedPerDate[$dk]
    }
    $first = $afterDel + 1; $newLast = $afterDel + $added
    Retry { $cs.Range($cs.Cells.Item(2, 1), $cs.Cells.Item($csvLast, $valueCols)).Copy() | Out-Null; $null } "copy"
    Start-Sleep -Seconds 1
    Retry { $sheet.Range($sheet.Cells.Item($first, 1), $sheet.Cells.Item($newLast, $valueCols)).PasteSpecial(-4163) | Out-Null; $null } "paste"
    try { $excel.CutCopyMode = $false } catch {}
    # formula col Q: copy template from the row above the block (or row 2) and AutoFill
    $src = [Math]::Max(2, $first - 1)
    if (-not ([string]$sheet.Cells.Item($src, $formulaCol).Formula).StartsWith('=')) { $sheet.Cells.Item($src, $formulaCol).Formula = $qf }
    Retry { $sheet.Cells.Item($src, $formulaCol).AutoFill($sheet.Range($sheet.Cells.Item($src, $formulaCol), $sheet.Cells.Item($newLast, $formulaCol)), 0) | Out-Null; $null } "fillQ"
  } else { $newLast = $afterDel }
  Retry { $csvWb.Close($false); $null } "closeCsv"
  $sum.added = $added; $sum.addedPerDate = $addedPerDate
  Log ("Appended {0} rows  {1}" -f $added, (($addedPerDate.GetEnumerator() | sort Name | % { "$($_.Name)=$($_.Value)" }) -join ' ')) Green

  # ---- verify: last row, Q filled, duplicates in window block
  $finalLast = Retry { $sheet.Cells.Item($sheet.Rows.Count, 1).End(-4162).Row } "final"
  $qLast = Retry { $sheet.Cells.Item($sheet.Rows.Count, $formulaCol).End(-4162).Row } "qLast"
  $sum.oldLast = $oldLast; $sum.afterDelete = $afterDel; $sum.newLast = $finalLast; $sum.qLast = $qLast
  $sum.qLastFormula = [string]$sheet.Cells.Item($finalLast, $formulaCol).Formula
  if ($finalLast -ne $oldLast - $hits.Count + $added) { throw "row math mismatch: $finalLast vs $($oldLast - $hits.Count + $added)" }
  if ($qLast -ne $finalLast) { throw "Q ends at $qLast but data ends at $finalLast" }
  $dup = 0
  if ($added -gt 0) {
    $blk = $sheet.Range($sheet.Cells.Item($afterDel + 1, 1), $sheet.Cells.Item($finalLast, $valueCols)).Value2
    $seen = @{}
    for ($r = 1; $r -le $added; $r++) { $key = (1..$valueCols | % { [string]$blk[$r, $_] }) -join '|'; if ($seen.ContainsKey($key)) { $dup++ } else { $seen[$key] = 1 } }
  }
  # leftover window-dated rows above the new block?
  $leftover = 0
  $lo2 = [Math]::Max(2, $afterDel - 30000)
  if ($afterDel -ge 2) {
    $vv = $sheet.Range($sheet.Cells.Item($lo2, $dateCol), $sheet.Cells.Item($afterDel, $dateCol)).Value2
    for ($r = 1; $r -le ($afterDel - $lo2 + 1); $r++) { $v = if ($vv -is [Array]) { $vv[$r, 1] } else { $vv }; $k = DateKey $v; if ($null -ne $k -and $k -ge $startSer -and $k -le $endSer) { $leftover++ } }
  }
  $sum.exactDuplicateRowsInNewBlock = $dup; $sum.windowRowsLeftAboveBlock = $leftover
  if ($leftover -gt 0) { throw "$leftover window-dated rows still above the new block - NOT saving" }
  Log "Rows after: last row $finalLast ($($finalLast-1) data rows). Q filled to $qLast. Exact-duplicate rows in new block: $dup" Green
  $sum.sort = Sort-ITA $sheet $excel $finalLast $qf
  }

  if ($testCopy) {
    $excel.Calculation = -4105
    Retry { $wb.Save(); $null } "saveCopy"
    Log "Saved TEST COPY $testCopy" Magenta
  } else {
    Retry { $excel.EnableEvents = $true; $excel.ScreenUpdating = $true; $null } "restore"
    Log "NOT_SAVED (final Save deferred to final_save)" Gray
  }
  $sum.sheet = [string]$sheet.Name
  $sum.ok = $true
  Write-Host "==== DONE ====" -ForegroundColor Cyan
} catch {
  $sum.error = [string]$_; Log "ERROR: $_" Red; throw
} finally {
  if ($ownExcel -and $excel) {
    try { if ($wb) { $wb.Close($false) } } catch {}
    try { $excel.Quit() } catch {}
    [void][Runtime.InteropServices.Marshal]::ReleaseComObject($excel)
  }
  ($sum | ConvertTo-Json -Depth 5) | Set-Content $summaryPath -Encoding UTF8
}
