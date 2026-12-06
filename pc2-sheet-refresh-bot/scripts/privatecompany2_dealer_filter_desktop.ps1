# PC2 Sheet Refresh Bot - privatecompany2 Cron dealer filter (2026-10-31, Owner "do options 3 and 4"): loans whose BOB Dealer is not
# Store 2/3 (today: <QUOTE_IDS>, dealer "PrivateCompany") were on privatecompany2 Cron every day and the chain rejected
# them at export. This keeps them off the sheet instead. Only privatecompany2 Cron!A2 changes; Auth Cron (same BOB filter) is NOT touched.
#   apply - (before sync) wraps the existing A2 spill formula once:  =LET(pc2v,<original>,pc2d,XLOOKUP(loan id,BOB!A:A,BOB!H:H),
#           pc2dealerok,<dealer in the chain's allowed list>,FILTER(pc2v,pc2dealerok,""))   - idempotent (marker 'pc2dealerok'),
#           the original formula is written to DEALER_ORIG first. Any error = A2 put back as it was, exit non-zero (pipeline WARNs).
#   check - (after CalculateFull, before the Cron fit) reads BOB and logs which loans the filter dropped (loan, customer, dealer,
#           status) plus privatecompany2 Cron rows before/after. If it dropped more than DEALER_MAX_DROP (default 10) - e.g. blank Dealer
#           cells - it UNWRAPS A2 back to the original formula, recalcs privatecompany2 Cron and reports reverted=true (nothing lost).
# Production attaches through the READY gate (never Saves); test mode (DEALER_OWN_EXCEL=1) uses its own hidden Excel on a COPY.
$ErrorActionPreference = "Stop"
$phase = "$env:DEALER_PHASE".ToLower()
$dl = if ($env:DEALER_WORKDIR) { $env:DEALER_WORKDIR } else { "$env:USERPROFILE\Downloads" }
$logPath = Join-Path $dl "privatecompany2_dealer_$($phase)_log.txt"
$summaryPath = $env:DEALER_SUMMARY
$ownExcel = ($env:DEALER_OWN_EXCEL -eq "1")
$maxDrop = 10; if ($env:DEALER_MAX_DROP) { [void][int]::TryParse($env:DEALER_MAX_DROP, [ref]$maxDrop) }
$allowed = @(($env:DEALER_ALLOWED -split '\|') | Where-Object { $_ } | ForEach-Object { $_.Trim().ToLowerInvariant() })
"" | Set-Content -Path $logPath -Encoding UTF8
function Log($m) { $line = "$(Get-Date -Format o) $m"; Add-Content -Path $logPath -Value $line; Write-Output $line }
function Invoke-ComRetry([scriptblock]$Action, [string]$Label, [int]$MaxTries = 40) {
  for ($t = 1; $t -le $MaxTries; $t++) {
    try { return (& $Action) } catch {
      $hr = 0; try { $hr = [int]$_.Exception.HResult } catch {}
      $busy = (@(-2147418111, -2147417850, -2146827282) -contains $hr) -or ("$($_.Exception.Message)" -match 'RPC_E_CALL_REJECTED|RETRYLATER|rejected|busy')
      if (-not $busy -or $t -eq $MaxTries) { throw }
      Start-Sleep -Milliseconds (300 * [Math]::Min($t, 10))
    }
  }
}
$MARK = "pc2dealerok"
$S = [ordered]@{ ok = $false; phase = $phase; error = $null; applied = $false; already = $false; changed = $false; restored = $false
  reverted = $false; candidates = $null; dropped = @(); droppedCount = $null; rowsBefore = $null; rowsAfter = $null; bobSheet = $null; warnings = @() }
$xl = $null; $wb = $null; $ws = $null; $ourPid = 0; $orig = $null
try {
  if ($allowed.Count -eq 0) { throw "DEALER_ALLOWED is empty" }
  if ($ownExcel) {
    Add-Type -Namespace DL -Name W -MemberDefinition '[DllImport("user32.dll")] public static extern int GetWindowThreadProcessId(System.IntPtr h, out int p);'
    $xl = New-Object -ComObject Excel.Application
    [void][DL.W]::GetWindowThreadProcessId([IntPtr]$xl.Hwnd, [ref]$ourPid); Log "OWN hidden Excel PID=$ourPid (test mode)"; if ($env:DEALER_PID_FILE) { Set-Content -Path $env:DEALER_PID_FILE -Value $ourPid -Encoding ASCII }
    $xl.Visible = $false; $xl.DisplayAlerts = $false; $xl.AskToUpdateLinks = $false; $xl.EnableEvents = $false
    $wb = $xl.Workbooks.Open($env:WORKBOOK_PATH, 0, $false); if ($wb.ReadOnly) { throw "copy opened read-only" }
    $xl.Calculation = -4135
    if ($phase -eq "check" -and $env:DEALER_TEST_CALC -eq "1") { Log "TEST: CalculateFull on the copy"; $xl.CalculateFull() }
  } else {
    . (Join-Path $PSScriptRoot "pc2_excel_gate.ps1")
    Wait-PC2ExcelReady -Label "privatecompany2 dealer $phase" -LogPath $logPath
    if (-not $script:PC2Gate.Ok) { throw "Excel not ready / Test PC2 not open (READY gate) - nothing changed" }
    $xl = $script:PC2Gate.Excel; $wb = $script:PC2Gate.Workbook; Log "Attached to active Excel; using $($wb.FullName)"
  }
  $ws = $null; $bob = @()
  foreach ($sh in @($wb.Worksheets)) { $nm = [string]$sh.Name; if ($nm -ceq "privatecompany2 Cron") { $ws = $sh }; if ($nm -match '^(?i)BOB(\b|\s*-|$)') { $bob += $sh } }
  if (-not $ws) { throw "no 'privatecompany2 Cron' tab" }
  if ($bob.Count -ne 1) { throw "expected one BOB tab, found $($bob.Count)" }
  $bs = $bob[0]; $S.bobSheet = [string]$bs.Name
  $f = [string]$ws.Range("A2").Formula2; $orig = $f
  if ($phase -eq "apply") {
    if ($f.Contains($MARK)) { $S.applied = $true; $S.already = $true; Log "privatecompany2 Cron A2 already has the dealer filter - nothing to change" }
    else {
      $bq = "'" + ([string]$bs.Name).Replace("'", "''") + "'"
      if (-not $f.StartsWith("=VSTACK(") -or -not $f.Contains("$bq!AW:AY")) { throw "privatecompany2 Cron A2 is not the expected VSTACK(FILTER($bq!AW:AY ...)) formula - nothing changed: $($f.Substring(0,[Math]::Min(120,$f.Length)))" }
      if ([string]$bs.Range("A1").Text -ne "Loan" -or [string]$bs.Range("H1").Text -ne "Dealer") { throw "BOB A1/H1 are '$($bs.Range('A1').Text)'/'$($bs.Range('H1').Text)', expected Loan/Dealer - nothing changed" }
      if ($env:DEALER_ORIG) { Add-Content -Path $env:DEALER_ORIG -Value "$(Get-Date -Format o) privatecompany2 Cron!A2 BEFORE dealer filter:`r`n$f`r`n" -Encoding UTF8 }
      $lst = ($allowed | ForEach-Object { '"' + $_.Replace('"', '""') + '"' }) -join ","
      $new = "=LET(pc2v," + $f.Substring(1) + ",pc2d,XLOOKUP(INDEX(pc2v,,3),$bq!A:A,$bq!H:H,`"`",0),$MARK,ISNUMBER(MATCH(LOWER(TRIM(pc2d&`"`")),{" + $lst + "},0)),FILTER(pc2v,$MARK,`"`"))"
      $S.changed = $true
      Invoke-ComRetry { $ws.Range("A2").Formula2 = $new; $null } "WriteA2"
      $back = [string]$ws.Range("A2").Formula2
      if (-not $back.Contains($MARK)) { throw "A2 did not keep the new formula" }
      $S.applied = $true; Log "APPLIED dealer filter to privatecompany2 Cron!A2 (allowed dealers: $($allowed -join ', '))"
    }
  } elseif ($phase -eq "check") {
    if (-not $f.Contains($MARK)) { Log "privatecompany2 Cron A2 has no dealer filter - nothing to check"; $S.ok = $true; return }
    $S.applied = $true
    $hdr = @{}; $lastCol = [int]$bs.Cells.Item(1, $bs.Columns.Count).End(-4159).Column
    $h = $bs.Range($bs.Cells.Item(1, 1), $bs.Cells.Item(1, $lastCol)).Value2
    for ($c = 1; $c -le $lastCol; $c++) { $n = [string]$h[1, $c]; if ($n -and -not $hdr.ContainsKey($n)) { $hdr[$n] = $c } }
    foreach ($n in "Loan", "Customer", "Dealer", "Loan Status", "Autopay Tag", "Contract Status", "Final Status") { if (-not $hdr.ContainsKey($n)) { throw "BOB has no '$n' header" } }
    $last = [int]$bs.Cells.Item($bs.Rows.Count, 1).End(-4162).Row
    function Col($n) { return ,$bs.Range($bs.Cells.Item(2, $hdr[$n]), $bs.Cells.Item($last, $hdr[$n])).Value2 }
    $L = Col "Loan"; $C = Col "Customer"; $D = Col "Dealer"; $O = Col "Loan Status"; $AV = Col "Autopay Tag"; $AW = Col "Contract Status"; $AX = Col "Final Status"
    $cand = 0; $drop = @()
    for ($i = 1; $i -le ($last - 1); $i++) {
      $st = ([string]$AW[$i, 1]).ToLowerInvariant()
      if (($st -eq "0 pay due" -or $st -eq "1+ pay dpd") -and ([string]$AX[$i, 1]).ToLowerInvariant() -eq "keep" -and ([string]$AV[$i, 1]).ToLowerInvariant() -eq "keep") {
        $cand++
        $dv = ([string]$D[$i, 1]).Trim().ToLowerInvariant()
        if ($allowed -notcontains $dv) { $drop += [ordered]@{ loan = [string]$L[$i, 1]; customer = [string]$C[$i, 1]; dealer = [string]$D[$i, 1]; status = [string]$O[$i, 1] } }
      }
    }
    $sp = 0; try { $r = $ws.Range("A2").SpillingToRange; if ($r -ne $null) { $sp = [int]$r.Rows.Count } } catch {}
    $S.candidates = $cand; $S.dropped = @($drop); $S.droppedCount = $drop.Count; $S.rowsBefore = $cand; $S.rowsAfter = $sp
    Log "CHECK privatecompany2 Cron rows: $cand before the dealer filter -> $sp after; dropped $($drop.Count): $((@($drop | ForEach-Object { "$($_.loan) ($($_.customer), dealer '$($_.dealer)', $($_.status))" })) -join '; ')"
    if ($sp -ne ($cand - $drop.Count)) { $S.warnings += "privatecompany2 Cron shows $sp rows but BOB says $cand - $($drop.Count) = $($cand - $drop.Count)" }
    if ($drop.Count -gt $maxDrop) {
      $m = [regex]::Match($f, '^=LET\(pc2v,(.*),pc2d,XLOOKUP\(INDEX\(pc2v,,3\),', [Text.RegularExpressions.RegexOptions]::Singleline)
      if (-not $m.Success) { throw "would drop $($drop.Count) (> $maxDrop) but could not unwrap A2 - LEAVING IT, check by hand" }
      Invoke-ComRetry { $ws.Range("A2").Formula2 = "=" + $m.Groups[1].Value; $null } "UnwrapA2"
      Invoke-ComRetry { $ws.Calculate(); $null } "CalcPrivateCompany2"
      $sp2 = 0; try { $sp2 = [int]$ws.Range("A2").SpillingToRange.Rows.Count } catch {}
      $S.reverted = $true; $S.rowsAfter = $sp2; $S.applied = $false
      $S.warnings += "dealer filter would drop $($drop.Count) loans (more than $maxDrop) - original privatecompany2 Cron formula put back ($sp2 rows)"
      Log "REVERTED: would drop $($drop.Count) > $maxDrop - privatecompany2 Cron!A2 back to the original formula, $sp2 rows"
    }
  } else { throw "DEALER_PHASE must be apply or check (got '$phase')" }
  $S.ok = $true
} catch {
  $S.error = [string]$_.Exception.Message; Log "ERROR: $($S.error)"
  if ($S.changed -and $ws -ne $null -and $orig) { try { $ws.Range("A2").Formula2 = $orig; $S.restored = $true; $S.applied = $false; Log "RESTORED privatecompany2 Cron!A2 to the original formula" } catch { Log "FAIL restore: $($_.Exception.Message)" } }
} finally {
  if ($ownExcel -and $xl -ne $null) {
    if ($wb -ne $null) { try { $wb.Save(); Log "TEST COPY SAVED" } catch { Log "WARN test copy save failed: $($_.Exception.Message)" }; try { $wb.Close($false) } catch {} }
    try { $xl.Quit() } catch {}
    try { [Runtime.InteropServices.Marshal]::ReleaseComObject($xl) | Out-Null } catch {}
    Start-Sleep 3
    if ($ourPid -gt 0 -and (Get-Process -Id $ourPid -ErrorAction SilentlyContinue)) { Stop-Process -Id $ourPid -Force; Log "stopped our own Excel PID $ourPid" } else { Log "our Excel PID $ourPid exited" }
  }
  if ($summaryPath) { ($S | ConvertTo-Json -Depth 5) | Set-Content $summaryPath -Encoding UTF8 }
}
if ($S.ok) { exit 0 } else { exit 5 }
