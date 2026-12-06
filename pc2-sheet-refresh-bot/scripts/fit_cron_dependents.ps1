# Post-calc: on Cron/Dialer sheets, fit ONLY the dependent formula columns to the target height:
#   spill mode: target = A2 spill last row (column A / spill columns never written)
#   key mode:   target = last non-empty row of the static key column (key/value columns never written)
# 2026-11-10: the LIST_ID_B Crude PC2 + Dialer tab is gone and is no longer in this list.
#   PC2 1 + Dialer is spill-driven (A2 FILTER -> fit D:O to the A:C spill height, grow or shrink).
#   LIST_ID_A is a single A1 VSTACK spill (nothing to fit; not in this list).
#   '|optional' may appear after the mode (Name|spill|optional).
#   Tab renames (BOB/Inception stamps) are followed by Excel itself (in-place .Name rename); a row-2 formula or the
#   A2 spill formula holding #REF! (tab deleted instead of renamed) is a hard stop - nothing filled, no Save.
# Never Saves. Exits 1 if a spill sheet's A2 is not spilling / shows #SPILL!, or any sheet fails its verify pass.
$ErrorActionPreference = "Stop"
# CRON_FIT_LOG_PATH / CRON_FIT_SUMMARY_PATH override the paths (tests only; the bot never sets them)
$logPath = if ($env:CRON_FIT_LOG_PATH) { $env:CRON_FIT_LOG_PATH } else { "C:\Users\<user>\Downloads\fit_cron_dependents_log.txt" }
$summaryPath = if ($env:CRON_FIT_SUMMARY_PATH) { $env:CRON_FIT_SUMMARY_PATH } else { "C:\Users\<user>\Downloads\fit_cron_dependents_summary.json" }
function Log($m) {
  $line = "$(Get-Date -Format o) $m"
  # Never let a locked log file kill the fit. Retry briefly, then keep going with Write-Output only.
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

# CRON_FIT_SHEETS: comma list of "Sheet Name|spill" (target = A2 spill last row) or "Sheet Name|key=C"
# (target = last non-empty row of key column C; the key/value columns are never written). No "|" = spill.
# Append "|optional" to skip a missing sheet instead of failing (not used by the default list).
$defaultSheets = "P Cron|spill, privatecompany2 Cron|spill, Auth Inhouse Cron|spill, Auth Cron|spill, PC2 1 + Dialer|spill, PrivateCompany3 1+|spill, Friday Auth Cron|key=A"
$rawList = if ($env:CRON_FIT_SHEETS) { $env:CRON_FIT_SHEETS } else { $defaultSheets }
function Find-PC2SheetOnce($wb, [string]$want) {
  # Exact name first; else exactly ONE sheet whose name ends with the configured name (e.g. "LIST_ID_A- Delinquent Dialer").
  $exact = $null; $tail = @()
  $cnt = [int]$wb.Worksheets.Count
  if ($cnt -lt 1) { throw "workbook reported 0 worksheets (Excel disturbed)" }
  for ($i = 1; $i -le $cnt; $i++) {
    $s = $wb.Worksheets.Item($i)
    if ($null -eq $s) { throw "worksheet $i came back null (Excel disturbed)" }
    $n = [string]$s.Name
    if ($n -eq $want) { $exact = $s }
    elseif ($n.Trim().ToLower().EndsWith($want.Trim().ToLower())) { $tail += $s }
  }
  if ($exact) { return $exact }
  if ($tail.Count -eq 1) { Log "SHEET_MATCH '$want' -> '$($tail[0].Name)' (renamed tab, matched by name ending)" | Out-Host; return $tail[0] }
  if ($tail.Count -gt 1) { throw "SHEET_MATCH '$want' ambiguous: $(( $tail | % { $_.Name }) -join ', ')" }
  return $null
}
function Find-PC2Sheet([string]$want) {
  # Retries when Excel is disturbed (another workbook opening, busy, null COM objects): waits, re-attaches
  # to the target workbook via the READY gate, and looks again. Fails only after ~2 minutes of tries.
  $fast = ($env:CRON_FIT_FAST -eq "1")
  $maxTries = if ($fast) { 2 } else { 12 }
  $sleepSec = if ($fast) { 0 } else { 10 }
  for ($t = 1; $t -le $maxTries; $t++) {
    $why = ""
    try {
      if ($t -gt 1 -or $null -eq $script:wb) {
        Wait-PC2ExcelReady -Label "re-attach for '$want'" -LogPath $logPath | Out-Host
        if ($script:PC2Gate.Ok) { $script:wb = $script:PC2Gate.Workbook; $script:excel = $script:PC2Gate.Excel } else { throw "READY gate: $($script:PC2Gate.Reason)" }
      }
      $ws = Find-PC2SheetOnce $script:wb $want
      if ($ws) { if ($t -gt 1) { Log "SHEET_LOOKUP '$want' found on try $t/$maxTries" | Out-Host }; return $ws }
      $why = "not found"
    } catch { $why = [string]$_ ; if ($why -match 'ambiguous') { Log $why | Out-Host; return $null } }
    Log "SHEET_LOOKUP '$want' try $t/$maxTries failed ($why) - waiting and re-attaching" | Out-Host
    if ($sleepSec -gt 0) { Start-Sleep -Seconds $sleepSec }
  }
  return $null
}
function ConvertTo-ColIndex([string]$letters) {
  $n = 0; foreach ($ch in $letters.Trim().ToUpperInvariant().ToCharArray()) { if ($ch -lt 'A' -or $ch -gt 'Z') { throw "bad column '$letters'" }; $n = $n * 26 + ([int]$ch - 64) }; return $n
}
function Optional-SkipMessage([string]$want) {
  return "sheet '$want' not found"
}
$sheetEntries = @()
foreach ($item in @($rawList -split '\s*,\s*' | Where-Object { $_ })) {
  $parts = @($item -split '\|' | ForEach-Object { $_.Trim() } | Where-Object { $_ })
  $nm = $parts[0]
  $optional = $false
  $md = "spill"
  foreach ($p in $parts[1..($parts.Count)]) {
    if (-not $p) { continue }
    if ($p -match '^(?i)optional$') { $optional = $true }
    else { $md = $p }
  }
  if ($md -match '^(?i)key\s*=\s*([A-Za-z]{1,3})$') { $sheetEntries += ,[pscustomobject]@{ Name = $nm; Mode = "key"; KeyLetter = $matches[1].ToUpperInvariant(); KeyCol = (ConvertTo-ColIndex $matches[1]); Optional = $optional } }
  elseif ($md -match '^(?i)spill$') { $sheetEntries += ,[pscustomobject]@{ Name = $nm; Mode = "spill"; KeyLetter = ""; KeyCol = 0; Optional = $optional } }
  else { throw "CRON_FIT_SHEETS entry '$item': mode must be 'spill' or 'key=<column letter>' (optional flag allowed)" }
}
$sheetList = @($sheetEntries | ForEach-Object { $_.Name })
$dry = ($env:CRON_FIT_DRY_RUN -eq "1")
# READY gate (re-attach each try; waits while Excel is busy/calculating; fails only after the timeout)
. (Join-Path $PSScriptRoot "pc2_excel_gate.ps1")
Wait-PC2ExcelReady -Label "Cron fit start" -LogPath $logPath | Out-Host
if (-not $script:PC2Gate.Ok) { Log "FAIL target workbook not open (Excel not ready after the READY gate timeout)"; exit 2 }
$script:excel = $script:PC2Gate.Excel
$script:wb = $script:PC2Gate.Workbook
$excel = $script:excel; $wb = $script:wb
Log "Attached. $($wb.Name) Calculation=$($excel.Calculation) dryRun=$dry sheets=$($sheetList -join ', ')"
# Wait for any in-progress calculation to finish before reading spills/formulas
for ($i = 0; $i -lt 600; $i++) {
  $cs = [int](Invoke-ComRetry { $excel.CalculationState } "CalcState" 200)
  if ($cs -eq 0) { break }
  if ($i % 15 -eq 0) { Log "waiting for Excel calculation to finish (state=$cs)" }
  Start-Sleep -Seconds 1
}
$summary = @(); $failed = $false

foreach ($entry in $sheetEntries) {
 $name = $entry.Name; $mode = $entry.Mode; $keyColIdx = [int]$entry.KeyCol
 $sheetTries = if ($env:CRON_FIT_FAST -eq "1") { 1 } else { 3 }
 for ($st = 1; $st -le $sheetTries; $st++) {
  $res = [ordered]@{ sheet = $name; mode = $mode; keyCol = $entry.KeyLetter; tries = $st }
  try {
    $ws = $null
    # Keep only the Worksheet: Log/Wait text must never land in $ws (that made PowerShell walk every cell on Crude).
    # Assign first — never pipe a Worksheet (piping a COM sheet enumerates its cells).
    if ($entry.Optional) {
      # Optional: one lookup, no 2-minute retry. Missing -> skip with a plain message, do not fail the run.
      $found = $null
      try { $found = Find-PC2SheetOnce $script:wb $name } catch {
        if ([string]$_ -match 'ambiguous') { throw }
        Log "$name : optional lookup COM glitch ($_) - trying one re-attach"
        Wait-PC2ExcelReady -Label "re-attach optional '$name'" -LogPath $logPath | Out-Host
        if ($script:PC2Gate.Ok) { $script:wb = $script:PC2Gate.Workbook; $script:excel = $script:PC2Gate.Excel; $wb = $script:wb; $excel = $script:excel }
        $found = Find-PC2SheetOnce $script:wb $name
      }
    } else {
      $found = Find-PC2Sheet $name
    }
    $ws = $null
    if ($null -eq $found) { }
    elseif ($found -is [System.Array]) {
      foreach ($item in $found) {
        if ($null -ne $item -and $item -isnot [string]) { $ws = $item }
      }
    } else {
      if ($found -isnot [string]) { $ws = $found }
    }
    if (-not $ws) {
      if ($entry.Optional) {
        $skipMsg = Optional-SkipMessage $name
        Log "$name : $skipMsg - skipped (optional)"
        $res.ok = $true; $res.skipped = $true; $res.skip_reason = $skipMsg; $res.verified = $true
        break
      }
      throw "sheet not found"
    }
    if ($mode -eq "key") {
      # Key-column sheet (no A2 spill): target = last non-empty row of the static key column. Never written.
      $width = 0
      $spillLast = [int](Invoke-ComRetry { $ws.Cells.Item($ws.Rows.Count, $keyColIdx).End(-4162).Row } "$name-KeyLast")
      if ($spillLast -lt 2) { throw "key column $($entry.KeyLetter) is empty - not fitting" }
      $rows = $spillLast - 1
      $res.keyRows = $rows; $res.spillLastRow = $spillLast; $res.targetLastRow = $spillLast
    } else {
    $a2 = Invoke-ComRetry { $ws.Cells.Item(2,1) } "$name-A2"
    $a2Text = [string](Invoke-ComRetry { $a2.Text } "$name-A2Text")
    if ($a2Text -eq "#SPILL!") { throw "A2 shows #SPILL! (column A not touched)" }
    if (-not [bool](Invoke-ComRetry { $a2.HasSpill } "$name-HasSpill")) { throw "A2 is not a spilling formula (column A not touched)" }
    $a2F = [string](Invoke-ComRetry { $a2.Formula2 } "$name-A2Formula")
    if ($a2F.Contains("#REF!")) { throw "#REF! in the A2 spill formula (a source tab was deleted, not renamed) - column A not touched" }
    # Read scalars only: returning a Range through a scriptblock makes PowerShell enumerate its cells.
    $rows = [int](Invoke-ComRetry { $ws.Cells.Item(2,1).SpillingToRange.Rows.Count } "$name-SpillRows")
    $width = [int](Invoke-ComRetry { $ws.Cells.Item(2,1).SpillingToRange.Columns.Count } "$name-SpillCols")
    if ($width -lt 1 -or $width -gt 20 -or $rows -lt 1) { throw "Unexpected spill size rows=$rows width=$width - not fitting" }
    $spillLast = 1 + $rows
    $res.spillRows = $rows; $res.spillWidth = $width; $res.spillLastRow = $spillLast; $res.targetLastRow = $spillLast
    }
    $maxCol = [Math]::Min(60, [int](Invoke-ComRetry { $ws.UsedRange.Column + $ws.UsedRange.Columns.Count - 1 } "$name-UsedCols"))
    # #REF! pre-scan BEFORE any write: a row-2 formula pointing at a deleted tab stops this sheet with nothing filled
    for ($c = $width + 1; $c -le $maxCol; $c++) {
      if ($c -eq $keyColIdx) { continue }
      $rc2 = Invoke-ComRetry { $ws.Cells.Item(2,$c) } "$name-RefScan-$c"
      if (-not [bool](Invoke-ComRetry { $rc2.HasFormula } "$name-RefScanHasF$c")) { continue }
      $rowF = [string](Invoke-ComRetry { $rc2.Formula2 } "$name-RefScanF2-$c")
      if ($rowF.Contains("#REF!")) { throw "#REF! in row-2 formula of col $c (a source tab was deleted, not renamed) - not fitting" }
    }
    $deps = @()
    for ($c = $width + 1; $c -le $maxCol; $c++) {
      if ($c -eq $keyColIdx) { continue }   # key column: never written
      $cell = Invoke-ComRetry { $ws.Cells.Item(2,$c) } "$name-C2-$c"
      if (-not [bool](Invoke-ComRetry { $cell.HasFormula } "$name-HasF$c")) { continue }   # value columns: never written
      if (Test-SpillFormulaCell $cell) { Log "$name : col $c is a spill formula - NOT copied"; continue }
      $before = [int](Invoke-ComRetry { $ws.Cells.Item($ws.Rows.Count,$c).End(-4162).Row } "$name-Before$c")
      if ($dry) { $deps += ,[ordered]@{ col = $c; before = $before; after = $before; dryRun = $true }; continue }
      if ($spillLast -gt 2) {
        Invoke-ComRetry { $ws.Cells.Item(2,$c).AutoFill($ws.Range($ws.Cells.Item(2,$c), $ws.Cells.Item($spillLast,$c)), 0) | Out-Null; $null } "$name-Fill$c"
      }
      $now = [int](Invoke-ComRetry { $ws.Cells.Item($ws.Rows.Count,$c).End(-4162).Row } "$name-Now$c")
      if ($now -gt $spillLast) {
        Invoke-ComRetry { $ws.Range($ws.Cells.Item($spillLast+1,$c), $ws.Cells.Item($now,$c)).ClearContents() | Out-Null; $null } "$name-Trim$c"
      }
      $after = [int](Invoke-ComRetry { $ws.Cells.Item($ws.Rows.Count,$c).End(-4162).Row } "$name-After$c")
      $deps += ,[ordered]@{ col = $c; before = $before; after = $after }
    }
    # Independent recount so a column can never be skipped silently
    $expect = 0
    for ($c = $width + 1; $c -le $maxCol; $c++) {
      if ($c -eq $keyColIdx) { continue }
      $cc = Invoke-ComRetry { $ws.Cells.Item(2,$c) } "$name-Re$c"
      if ([bool](Invoke-ComRetry { $cc.HasFormula } "$name-ReHasF$c") -and -not (Test-SpillFormulaCell $cc)) { $expect++ }
    }
    if ($expect -ne @($deps).Count) { throw "dependent column detection mismatch: found $(@($deps).Count), recount $expect" }
    $res.dependents = $deps
    $lastCol = $width; foreach ($d in $deps) { if ($d.col -gt $lastCol) { $lastCol = $d.col } }
    $err = 0; try { $err = [int]$ws.Range($ws.Cells.Item(2,1), $ws.Cells.Item($spillLast,$lastCol)).SpecialCells(-4123,16).Count } catch { $err = 0 }
    $res.errorCells = $err
    if ($mode -eq "spill") {
      $res.a3HasFormula = [bool]$ws.Cells.Item(3,1).HasFormula
      if ($res.a3HasFormula) { throw "A3 still has a formula (copied spill) - fix column A manually" }
    }
    if (@($deps).Count -eq 0) { throw "no dependent formula columns found in row 2" }
    $bad = @($deps | Where-Object { $_.after -ne $spillLast }).Count
    if ($dry) { Log "$name : DRY RUN - $bad dependent column(s) would change" ; $bad = 0 }
    if ($bad -gt 0) { throw "$bad dependent column(s) did not end at row $spillLast" }
    $how = if ($mode -eq "key") { "key col $($entry.KeyLetter) rows=$rows" } else { "spill rows=$rows width=$width" }
    Log "$name : $how lastRow=$spillLast; dependents $(($deps | ForEach-Object { "c$($_.col):$($_.before)->$($_.after)" }) -join ', '); errorCells=$err"
    $res.ok = $true
    break
  } catch {
    $res.ok = $false; $res.error = [string]$_
    # Real sheet problems (#SPILL!, no spill, copied A3, wrong size) are not retried; COM/lookup glitches are.
    $hard = ($res.error -match '#SPILL!|#REF!|not a spilling formula|A3 still has a formula|Unexpected spill size|key column .* is empty|ambiguous')
    if (-not $hard -and $st -lt $sheetTries) {
      Log "$name : try $st/$sheetTries hit '$($res.error)' - waiting 15s, re-attaching, retrying this sheet"
      if ($env:CRON_FIT_FAST -ne "1") { Start-Sleep -Seconds 15 }
      Wait-PC2ExcelReady -Label "re-attach before retry of '$name'" -LogPath $logPath | Out-Host
      if ($script:PC2Gate.Ok) { $script:wb = $script:PC2Gate.Workbook; $script:excel = $script:PC2Gate.Excel; $wb = $script:wb; $excel = $script:excel }
      continue
    }
    $failed = $true; Log "$name : FAIL $_"
  }
 }
 $summary += ,$res
}
# ---- Independent VERIFY pass after all fits: re-read every sheet's A2 spill height and every dependent
# column's last row; any mismatch (or a sheet that could not be fitted) fails the step.
if (-not $dry) {
  Wait-PC2ExcelReady -Label "Cron fit done, before verify" -LogPath $logPath | Out-Host
  if (-not $script:PC2Gate.Ok) { Log "CRON_VERIFY FAIL Excel not ready"; $failed = $true }
  else {
    $script:wb = $script:PC2Gate.Workbook; $script:excel = $script:PC2Gate.Excel
    foreach ($res in $summary) {
      if (-not $res.ok) { continue }
      if ($res.skipped) { Log "CRON_VERIFY SKIP $($res.sheet): $($res.skip_reason)"; continue }
     for ($vt = 1; $vt -le 3; $vt++) {
      try {
        $ws = $null
        $found = Find-PC2Sheet $res.sheet
        $ws = $null
        if ($null -eq $found) { }
        elseif ($found -is [System.Array]) {
          foreach ($item in $found) {
            if ($null -ne $item -and $item -isnot [string]) { $ws = $item }
          }
        } else {
          if ($found -isnot [string]) { $ws = $found }
        }
        if (-not $ws) { throw "sheet not found on verify" }
        if ($res.mode -eq "key") {
          $kc = ConvertTo-ColIndex $res.keyCol
          $vLast = [int](Invoke-ComRetry { $ws.Cells.Item($ws.Rows.Count, $kc).End(-4162).Row } "$($res.sheet)-VKey")
        } else {
          $vRows = [int](Invoke-ComRetry { $ws.Cells.Item(2,1).SpillingToRange.Rows.Count } "$($res.sheet)-VSpill")
          $vLast = 1 + $vRows
        }
        $mism = @()
        foreach ($d in $res.dependents) {
          $l = [int](Invoke-ComRetry { $ws.Cells.Item($ws.Rows.Count, [int]$d.col).End(-4162).Row } "$($res.sheet)-V$($d.col)")
          $d.verifiedLast = $l
          if ($l -ne $vLast) { $mism += "c$($d.col)=$l" }
        }
        $res.verifySpillLastRow = $vLast
        if ($vLast -ne $res.spillLastRow) { $mism += "spill moved $($res.spillLastRow)->$vLast" }
        if ($mism.Count -gt 0) { throw "VERIFY mismatch vs target last row ${vLast} ($($res.mode)): $($mism -join ', ')" }
        $res.verified = $true
        Log "CRON_VERIFY OK $($res.sheet) ($($res.mode)): target last row $vLast; all $(@($res.dependents).Count) dependent column(s) end at $vLast"
        break
      } catch {
        $verr = [string]$_
        if ($verr -notmatch 'VERIFY mismatch' -and $vt -lt 3) {
          Log "CRON_VERIFY $($res.sheet) try $vt/3 hit '$verr' - waiting 15s and retrying"
          if ($env:CRON_FIT_FAST -ne "1") { Start-Sleep -Seconds 15 }
          Wait-PC2ExcelReady -Label "re-attach before verify retry" -LogPath $logPath | Out-Host
          if ($script:PC2Gate.Ok) { $script:wb = $script:PC2Gate.Workbook; $script:excel = $script:PC2Gate.Excel }
          continue
        }
        $failed = $true; $res.ok = $false; $res.verified = $false; $res.error = $verr; Log "CRON_VERIFY FAIL $($res.sheet): $verr"
        break
      }
     }
    }
  }
}
($summary | ConvertTo-Json -Depth 6) | Set-Content $summaryPath -Encoding UTF8
if ($failed) { Log "CRON_FIT FAILED"; exit 1 }
Log "CRON_FIT_DONE"
