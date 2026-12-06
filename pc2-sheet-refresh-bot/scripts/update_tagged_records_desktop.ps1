# PC2 Sheet Refresh Bot - Tagged Records refresh (2026-10-31, Owner): paste the PrivateCompany1 TagDataLog CSV ("Take off Autopay",
# 1/1/2026..today) into the Tagged Records tab (values A-S), fit T ("Delete") and U ("Num Fix") exactly to the data rows,
# recalc that one sheet, verify, then rename the tab "Tagged Records M-D h-mmam".
# 2026-10-31 1:31 AM (Owner "yes add that to it to map it"): V "QuoteId" = the Policy Number's QuoteId from Inception Sales
# (L ContractNumber -> A QuoteId), falling back to PrivateCompany8 Trans (C PolicyNumber -> A QuoteId). Created once if missing,
# then extended/trimmed with T and U every run. The crons still match by policy number / phone (unchanged).
# NON-FATAL by design: every check runs BEFORE the sheet is touched; if anything fails AFTER the first write, the tab is put
# back exactly as it was (values A-S, T/U formulas, old name) and the script exits non-zero. The pipeline then logs a warning
# and the refresh/crons carry on with the old tag list.
# Production: attaches to the running Excel through the READY gate (never opens a second copy, never Saves - final_save does).
# Test mode (TAGGED_OWN_EXCEL=1): starts its OWN hidden Excel, opens $env:WORKBOOK_PATH (a COPY), saves that copy, and closes
# only the Excel PID it started.
$ErrorActionPreference = "Stop"
$csvPath = $env:TAGGED_CSV
$dl = if ($env:TAGGED_WORKDIR) { $env:TAGGED_WORKDIR } else { "$env:USERPROFILE\Downloads" }
$logPath = Join-Path $dl "tagged_records_update_log.txt"
$summaryPath = if ($env:TAGGED_SUMMARY) { $env:TAGGED_SUMMARY } else { Join-Path $dl "tagged_records_update_summary.json" }
$ownExcel = ($env:TAGGED_OWN_EXCEL -eq "1")
$expected = 0; if ($env:TAGGED_EXPECTED_ROWS) { [void][int]::TryParse($env:TAGGED_EXPECTED_ROWS, [ref]$expected) }
$COLS = @("Total Records","Date Range","Tag Name","Customer Name","State","Phone1","Phone2","Email","Tag Date","Tagged By","Policies","Disposition","Policy Number","Description","Effective Date","Status","Product Name","Response Code","Cancel Date")

function Log($m) { $line = "$(Get-Date -Format o) $m"; Add-Content -Path $logPath -Value $line; Write-Output $line }
"" | Set-Content -Path $logPath -Encoding UTF8
function Invoke-ComRetry([scriptblock]$Action, [string]$Label, [int]$MaxTries = 60) {
  for ($t = 1; $t -le $MaxTries; $t++) {
    try { return (& $Action) } catch {
      $hr = 0; try { $hr = [int]$_.Exception.HResult } catch {}
      $busy = (@(-2147418111, -2147417850, -2146827282) -contains $hr) -or ("$($_.Exception.Message)" -match 'RPC_E_CALL_REJECTED|RETRYLATER|rejected|busy')
      if (-not $busy -or $t -eq $MaxTries) { Log "COM FAIL on $Label try=$t hr=$hr msg=$($_.Exception.Message)" | Out-Host; throw }
      Log "BUSY retry $t/$MaxTries on $Label" | Out-Host; Start-Sleep -Milliseconds (300 * [Math]::Min($t, 10))
    }
  }
}

$S = [ordered]@{ ok = $false; error = $null; restored = $false; touched = $false; workbook = $env:WORKBOOK_PATH; csvPath = $csvPath
  oldName = $null; newName = $null; oldLast = $null; newLast = $null; dataRows = $null; csvRows = $null; tFormula = $null; uFormula = $null
  tLast = $null; uLast = $null; vLast = $null; vErrors = $null; vMapped = $null; vUnmapped = @(); vCreated = $false; vFormula = $null; uErrors = $null; tNotDelete = $null; ownExcelPid = $null; saved = $null }
$xl = $null; $wb = $null; $ws = $null; $ourPid = 0; $snapAS = $null; $snapTU = $null; $snapLast = 0
try {
  if (-not $csvPath -or -not (Test-Path -LiteralPath $csvPath)) { throw "TagDataLog CSV not found: $csvPath" }
  if ($ownExcel) {
    Add-Type -Namespace TR -Name W -MemberDefinition '[DllImport("user32.dll")] public static extern int GetWindowThreadProcessId(System.IntPtr h, out int p);'
    $xl = New-Object -ComObject Excel.Application
    [void][TR.W]::GetWindowThreadProcessId([IntPtr]$xl.Hwnd, [ref]$ourPid); $S.ownExcelPid = $ourPid
    Log "OWN hidden Excel PID=$ourPid (test mode) opening $env:WORKBOOK_PATH"
    $xl.Visible = $false; $xl.DisplayAlerts = $false; $xl.AskToUpdateLinks = $false; $xl.EnableEvents = $false
    $wb = $xl.Workbooks.Open($env:WORKBOOK_PATH, 0, $false)
    if ($wb.ReadOnly) { throw "copy opened read-only" }
    $xl.Calculation = -4135
  } else {
    . (Join-Path $PSScriptRoot "pc2_excel_gate.ps1")
    Wait-PC2ExcelReady -Label "Tagged Records paste start" -LogPath $logPath
    if (-not $script:PC2Gate.Ok) { throw "Excel not ready / Test PC2 not open (READY gate) - nothing changed" }
    $xl = $script:PC2Gate.Excel; $wb = $script:PC2Gate.Workbook
    Log "Attached to active Excel; using $($wb.FullName)"
    Invoke-ComRetry { $xl.DisplayAlerts = $false; $xl.EnableEvents = $false; $xl.Calculation = -4135; $null } "AppPrep"
  }
  $m = @(); foreach ($sh in @($wb.Worksheets)) { if ([string]$sh.Name -match '^(?i)Tagged Records') { $m += $sh } }
  if ($m.Count -ne 1) { throw "expected exactly one 'Tagged Records' tab, found $($m.Count) - nothing changed" }
  $ws = $m[0]; $S.oldName = [string]$ws.Name; Log "SHEET '$($S.oldName)'"
  . (Join-Path $PSScriptRoot "pc2_filter_guard.ps1")
  $null = Assert-PC2SheetUnfiltered -Sheet $ws -LogFn ${function:Log}
  for ($c = 1; $c -le 19; $c++) { if ([string]$ws.Cells.Item(1, $c).Text -ne $COLS[$c - 1]) { throw "sheet header col $c is '$($ws.Cells.Item(1,$c).Text)', expected '$($COLS[$c-1])' - nothing changed" } }
  if ([string]$ws.Range("T1").Text -ne "Delete" -or [string]$ws.Range("U1").Text -ne "Num Fix") { throw "T1/U1 headers are '$($ws.Range('T1').Text)'/'$($ws.Range('U1').Text)', expected Delete/Num Fix - nothing changed" }
  $tFormula = [string]$ws.Range("T2").Formula; $uFormula = [string]$ws.Range("U2").Formula
  if (-not $uFormula.StartsWith("=")) { throw "U2 has no formula ('$uFormula') - nothing changed" }
  if (-not $tFormula) { $tFormula = "Delete" }
  $S.tFormula = $tFormula; $S.uFormula = $uFormula
  # V "QuoteId": reuse the existing formula, or build it once from the Inception Sales / PrivateCompany8 Trans tabs
  $v1 = [string]$ws.Range("V1").Text; $vFormula = [string]$ws.Range("V2").Formula; $vCreate = $false
  if ($v1 -eq "QuoteId") {
    if (-not $vFormula.StartsWith("=")) { throw "V1 is QuoteId but V2 has no formula ('$vFormula') - nothing changed" }
  } elseif ($v1 -eq "" -and [string]$ws.Range("V2").Formula -eq "") {
    $inc = @(); $aut = @()
    foreach ($sh in @($wb.Worksheets)) { $nm = [string]$sh.Name; if ($nm -match '^(?i)Inception\s*Sales') { $inc += $sh }; if ($nm -match '^(?i)PrivateCompany8\s*Trans') { $aut += $sh } }
    if ($inc.Count -ne 1) { throw "QuoteId column: expected one Inception Sales tab, found $($inc.Count) - nothing changed" }
    if ([string]$inc[0].Range("A1").Text -ne "QuoteId" -or [string]$inc[0].Range("L1").Text -ne "ContractNumber") { throw "QuoteId column: Inception Sales A1/L1 are '$($inc[0].Range('A1').Text)'/'$($inc[0].Range('L1').Text)', expected QuoteId/ContractNumber - nothing changed" }
    $iq = "'" + ([string]$inc[0].Name).Replace("'", "''") + "'"
    $fallback = '""'
    if ($aut.Count -eq 1 -and [string]$aut[0].Range("A1").Text -eq "QuoteId" -and [string]$aut[0].Range("C1").Text -eq "PolicyNumber") {
      $aq = "'" + ([string]$aut[0].Name).Replace("'", "''") + "'"
      $fallback = "XLOOKUP(TRIM(`$M2),$aq!C:C,$aq!A:A,`"`",0)"
    } else { Log "WARN no usable PrivateCompany8 Trans tab - QuoteId uses Inception Sales only" }
    $vFormula = "=IF(TRIM(`$M2)=`"`",`"`",XLOOKUP(TRIM(`$M2),$iq!L:L,$iq!A:A,$fallback,0))"
    $vCreate = $true
    Log "QuoteId column V will be created: $vFormula"
  } else { throw "V1 is '$v1' (expected 'QuoteId' or empty) - nothing changed" }
  $S.vFormula = $vFormula
  $oldLast = [int]$ws.Cells.Item($ws.Rows.Count, 1).End(-4162).Row
  $snapLast = [Math]::Max([Math]::Max($oldLast, [int]$ws.Cells.Item($ws.Rows.Count, 22).End(-4162).Row), [Math]::Max([int]$ws.Cells.Item($ws.Rows.Count, 20).End(-4162).Row, [int]$ws.Cells.Item($ws.Rows.Count, 21).End(-4162).Row))
  $S.oldLast = $oldLast; Log "Old last row A=$oldLast (T/U/A max $snapLast)"
  # CSV checks (read-only) before any write
  $cw = Invoke-ComRetry { $xl.Workbooks.Open($csvPath, 0, $true) } "OpenCSV"
  try {
    $cs = $cw.Worksheets.Item(1)
    $csvLast = [int]$cs.Cells.Item($cs.Rows.Count, 1).End(-4162).Row
    $nc = [int]$cs.Cells.Item(1, $cs.Columns.Count).End(-4159).Column
    for ($c = 1; $c -le 19; $c++) { if ([string]$cs.Cells.Item(1, $c).Text -ne $COLS[$c - 1]) { throw "CSV header col $c is '$($cs.Cells.Item(1,$c).Text)' - nothing changed" } }
    if ($nc -ne 19) { throw "CSV has $nc columns, expected 19 - nothing changed" }
    if ($csvLast -lt 2) { throw "CSV has no data rows - nothing changed" }
    if ($expected -gt 0 -and ($csvLast - 1) -ne $expected) { throw "CSV has $($csvLast-1) rows in Excel but the download guard counted $expected - nothing changed" }
    $vals = $cs.Range("A2:S$csvLast").Value2
  } finally { try { $cw.Close($false) } catch {} }
  $S.csvRows = $csvLast - 1
  Log "CSV OK: $($csvLast-1) data rows, 19 columns"
  # snapshot for the restore
  $snapAS = $ws.Range("A1:S$snapLast").Value2
  $snapTU = $ws.Range("T1:V$snapLast").Formula
  # --- writes start here ---
  $S.touched = $true
  $newLast = $csvLast
  Invoke-ComRetry { $ws.Range("A2:V$([Math]::Max($snapLast, $newLast))").ClearContents() | Out-Null } "Clear"
  Log "Cleared A2:V$([Math]::Max($snapLast, $newLast))"
  Invoke-ComRetry { $ws.Range("A2:S$newLast").Value2 = $vals; $null } "PasteValues"
  Log "Pasted A2:S$newLast"
  if ($env:TAGGED_FORCE_FAIL -eq "after_paste") { throw "TEST: forced failure after paste (TAGGED_FORCE_FAIL=after_paste)" }
  Invoke-ComRetry { $ws.Range("T2:T$newLast").Formula = $tFormula; $null } "FillT"
  Invoke-ComRetry { $ws.Range("U2").Formula = $uFormula; if ($newLast -gt 2) { $ws.Range("U2").AutoFill($ws.Range("U2:U$newLast"), 0) | Out-Null }; $null } "FillU"
  if ($vCreate) { Invoke-ComRetry { $ws.Range("V1").Value2 = "QuoteId"; $null } "HeaderV"; $S.vCreated = $true }
  Invoke-ComRetry { $ws.Range("V2").Formula2 = $vFormula; if ($newLast -gt 2) { $ws.Range("V2").AutoFill($ws.Range("V2:V$newLast"), 0) | Out-Null }; $null } "FillV"
  Log "Filled T2:T$newLast, U2:U$newLast and V2:V$newLast (QuoteId)"
  Invoke-ComRetry { $ws.Calculate(); $null } "SheetCalc"
  $aLast = [int]$ws.Cells.Item($ws.Rows.Count, 1).End(-4162).Row
  $tLast = [int]$ws.Cells.Item($ws.Rows.Count, 20).End(-4162).Row
  $uLast = [int]$ws.Cells.Item($ws.Rows.Count, 21).End(-4162).Row
  $vLast = 0; for ($r = $newLast + 50; $r -ge 2; $r--) { if ([string]$ws.Cells.Item($r, 22).Formula -ne "") { $vLast = $r; break } }
  $uErr = 0; $tBad = 0; $uNoF = 0; $vErr = 0; $vNoF = 0; $vMapped = 0; $vUn = @()
  for ($r = 2; $r -le $newLast; $r++) {
    $vt = [string]$ws.Cells.Item($r, 22).Text
    if ($vt.StartsWith("#")) { $vErr++ } elseif ($vt -ne "") { $vMapped++ } else { $vUn += [string]$ws.Cells.Item($r, 13).Text }
    if (-not ([string]$ws.Cells.Item($r, 22).Formula).StartsWith("=")) { $vNoF++ }
    if (([string]$ws.Cells.Item($r, 21).Text).StartsWith("#")) { $uErr++ }
    if ([string]$ws.Cells.Item($r, 20).Text -ne "Delete") { $tBad++ }
    if (-not ([string]$ws.Cells.Item($r, 21).Formula).StartsWith("=")) { $uNoF++ }
  }
  $S.newLast = $newLast; $S.dataRows = $newLast - 1; $S.tLast = $tLast; $S.uLast = $uLast; $S.uErrors = $uErr; $S.tNotDelete = $tBad
  $S.vLast = $vLast; $S.vErrors = $vErr; $S.vMapped = $vMapped; $S.vUnmapped = @($vUn)
  Log "VERIFY V (QuoteId) last=$vLast (want $newLast); errors=$vErr, rows without formula=$vNoF; mapped $vMapped of $($newLast-1); unmapped policies: $($vUn -join ', ')"
  Log "VERIFY A last=$aLast T last=$tLast U last=$uLast (want $newLast); U errors=$uErr, U rows without formula=$uNoF, T not 'Delete'=$tBad"
  if ($aLast -ne $newLast -or $tLast -ne $newLast -or $uLast -ne $newLast -or $uErr -gt 0 -or $tBad -gt 0 -or $uNoF -gt 0 -or $vLast -ne $newLast -or $vErr -gt 0 -or $vNoF -gt 0) { throw "post-paste verify failed" }
  $now = Get-Date; $h12 = $now.Hour % 12; if ($h12 -eq 0) { $h12 = 12 }; $ap = if ($now.Hour -ge 12) { "pm" } else { "am" }
  $stamp = "Tagged Records {0}-{1} {2}-{3:D2}{4}" -f $now.Month, $now.Day, $h12, $now.Minute, $ap
  if ($stamp -ne $S.oldName) {
    foreach ($sh in @($wb.Worksheets)) { if ([string]$sh.Name -eq $stamp) { throw "a tab named '$stamp' already exists" } }
    Invoke-ComRetry { $ws.Name = $stamp; $null } "Rename"
  }
  $S.newName = [string]$ws.Name
  Log "Renamed '$($S.oldName)' -> '$($S.newName)'"
  Log "DONE Tagged Records rows $($oldLast-1) -> $($newLast-1), T/U/V fitted to row $newLast, 0 errors, QuoteId mapped $vMapped/$($newLast-1)"
  $S.ok = $true
} catch {
  $S.error = [string]$_.Exception.Message
  Log "ERROR: $($S.error)"
  if ($S.touched -and $ws -ne $null -and $snapAS -ne $null) {
    try {
      $ws.Range("A2:V$([Math]::Max($snapLast, [int]$ws.UsedRange.Row + [int]$ws.UsedRange.Rows.Count))").ClearContents() | Out-Null
      $ws.Range("A1:S$snapLast").Value2 = $snapAS
      $ws.Range("T1:V$snapLast").Formula = $snapTU
      if ([string]$ws.Name -ne $S.oldName) { $ws.Name = $S.oldName }
      $ws.Calculate()
      $S.restored = $true
      Log "RESTORED '$($S.oldName)' exactly as before (A1:V$snapLast) - the crons keep the old tag list"
    } catch { Log "FAIL restore: $($_.Exception.Message)" }
  } else { Log "WARN nothing was changed on the Tagged Records tab" }
} finally {
  if ($ownExcel -and $wb -ne $null) {
    try { $wb.Save(); $S.saved = [bool]$wb.Saved; Log "TEST COPY SAVED=$($S.saved)" } catch { Log "WARN test copy save failed: $($_.Exception.Message)" }
    try { $wb.Close($false) } catch {}
    try { $xl.Quit() } catch {}
    try { [Runtime.InteropServices.Marshal]::ReleaseComObject($xl) | Out-Null } catch {}
    Start-Sleep 4
    if ($ourPid -gt 0 -and (Get-Process -Id $ourPid -ErrorAction SilentlyContinue)) { Stop-Process -Id $ourPid -Force; Log "stopped our own Excel PID $ourPid" } else { Log "our Excel PID $ourPid exited" }
  } elseif (-not $ownExcel) { Log "SKIP_SAVE (final Save deferred to final_save)" }
  ($S | ConvertTo-Json -Depth 4) | Set-Content $summaryPath -Encoding UTF8
}
if ($S.ok) { exit 0 } elseif ($S.restored -or -not $S.touched) { exit 5 } else { exit 6 }
