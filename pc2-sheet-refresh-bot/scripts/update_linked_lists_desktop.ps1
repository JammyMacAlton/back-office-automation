# PC2 Sheet Refresh Bot - p- / Hold+Mod List link refresh (2026-10-31, Owner: "definitely refresh the links please ! thats important").
# The two tabs are formulas on Manager's  OneDrive files: p- <- [Master P-Compilation]Compilation,
# Hold+Mod List <- UNIQUE(VSTACK([PrivateCompany Holding List]compilation, [PrivateCompany2 Backouts New]compilation)). Excel only refreshes those
# cached values when someone opens Test PC2 and says yes to "update links" - the bot never did, so the lists could go stale.
#
# Two phases (env LINKS_PHASE), each run by the pipeline in its own PowerShell process under a HARD timeout:
#   probe  - starts its OWN hidden Excel (never the user's), opens every source read-only, checks it is reachable and has a
#            'compilation' sheet with the expected headers, reads its last-save time / author / rows, and works out the row
#            counts p- and Hold+Mod should have. Writes LINKS_PROBE (json). Touches nothing in Test PC2. Its Excel PID is written
#            to LINKS_PID_FILE at once so the pipeline can kill that one PID (by PID) on a timeout.
#   update - (production) attaches to the Excel that holds Test PC2 through the READY gate; (test, LINKS_OWN_EXCEL=1) its own
#            hidden Excel on a COPY. DisplayAlerts/AskToUpdateLinks off, then Workbook.UpdateLink for ONLY the sources the probe
#            passed, recalcs just p- and Hold+Mod List, verifies (spill rows, error cells, p- C covers the spill, counts vs probe)
#            and puts DisplayAlerts/AskToUpdateLinks back. Never Saves in production (final_save does).
# Sources must not be cloud-only on THIS PC: they are not synced here at all (they live only in the manager's OneDrive), so the
# probe opens them straight from SharePoint in a throw-away Excel - if that cannot open them in time, nothing is updated.
$ErrorActionPreference = "Stop"
$phase = "$env:LINKS_PHASE".ToLower()
$dl = if ($env:LINKS_WORKDIR) { $env:LINKS_WORKDIR } else { "$env:USERPROFILE\Downloads" }
$logPath = Join-Path $dl "linked_lists_$($phase)_log.txt"
$outPath = if ($phase -eq "probe") { $env:LINKS_PROBE } else { $env:LINKS_SUMMARY }
$ownExcel = ($phase -eq "probe") -or ($env:LINKS_OWN_EXCEL -eq "1")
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
function DocProp($wb, [string]$name) {
  try {
    $props = $wb.BuiltinDocumentProperties
    $it = [System.__ComObject].InvokeMember("Item", [Reflection.BindingFlags]::GetProperty, $null, $props, @($name))
    return [System.__ComObject].InvokeMember("Value", [Reflection.BindingFlags]::GetProperty, $null, $it, $null)
  } catch { return $null }
}
function Leaf([string]$u) { return [Uri]::UnescapeDataString(($u -split '[\\/]')[-1]) }
function KeyOf($v) { if ($v -eq $null) { return "" }; if ($v -is [double]) { return "n:" + $v.ToString("R") }; return "s:" + ([string]$v).ToLowerInvariant() }

$S = [ordered]@{ ok = $false; phase = $phase; error = $null; ownExcelPid = $null; sources = @(); expectedP = $null; expectedHM = $null
  before = $null; after = $null; updated = @(); skipped = @(); warnings = @(); restoredAlerts = $false }
$xl = $null; $wb = $null; $ourPid = 0; $oldDA = $null; $oldAsk = $null
try {
  if ($ownExcel) {
    Add-Type -Namespace LK -Name W -MemberDefinition '[DllImport("user32.dll")] public static extern int GetWindowThreadProcessId(System.IntPtr h, out int p);'
    $xl = New-Object -ComObject Excel.Application
    [void][LK.W]::GetWindowThreadProcessId([IntPtr]$xl.Hwnd, [ref]$ourPid); $S.ownExcelPid = $ourPid
    if ($env:LINKS_PID_FILE) { Set-Content -Path $env:LINKS_PID_FILE -Value $ourPid -Encoding ASCII }
    Log "OWN hidden Excel PID=$ourPid ($phase)"
    $xl.Visible = $false; $xl.DisplayAlerts = $false; $xl.AskToUpdateLinks = $false; $xl.EnableEvents = $false
  }
  if ($env:LINKS_FORCE_HANG -eq $phase) { Log "TEST: forced hang ($phase) - sleeping"; Start-Sleep -Seconds 100000 }

  if ($phase -eq "probe") {
    $srcs = @(($env:LINKS_SOURCES -split '\|') | Where-Object { $_ })
    if ($srcs.Count -eq 0) { throw "no LINKS_SOURCES given" }
    $want = @{ "master p-compilation.xlsx" = @("Loan ID", "P List", "Type"); "privatecompany holding list.xlsx" = @("LoanNumber", "Price", "check"); "privatecompany2 backouts new.xlsx" = @("Loan Id", "Amount fix", "Dispo") }
    $hm = New-Object 'System.Collections.Generic.HashSet[string]'; $hmSeen = 0
    foreach ($u in $srcs) {
      $leaf = Leaf $u; $r = [ordered]@{ url = $u; file = $leaf; ok = $false; error = $null; lastSave = $null; ageHours = $null; author = $null; rows = $null; openSeconds = $null }
      $t0 = Get-Date
      try {
        $sw = Invoke-ComRetry { $xl.Workbooks.Open($u, 0, $true) } "Open $leaf"
        $sw = $null; foreach ($w in @($xl.Workbooks)) { if ([string]$w.Name -ieq $leaf) { $sw = $w } }
        if (-not $sw) { throw "opened but not in Workbooks (protected view / placeholder?)" }
        $r.openSeconds = [Math]::Round(((Get-Date) - $t0).TotalSeconds, 1)
        $ls = DocProp $sw "Last Save Time"; if ($ls) { $r.lastSave = ([datetime]$ls).ToString("yyyy-MM-dd HH:mm:ss"); $r.ageHours = [Math]::Round(((Get-Date) - [datetime]$ls).TotalHours, 1) }
        $r.author = [string](DocProp $sw "Last Author")
        $cs = $null; foreach ($sh in @($sw.Worksheets)) { if ([string]$sh.Name -ieq "compilation") { $cs = $sh } }
        if (-not $cs) { throw "no 'compilation' sheet" }
        $exp = $want[$leaf.ToLowerInvariant()]
        if ($exp) { for ($c = 1; $c -le 3; $c++) { $h = ([string]$cs.Cells.Item(1, $c).Text).Trim(); if ($h -ne $exp[$c - 1]) { throw "compilation header col $c is '$h', expected '$($exp[$c-1])'" } } }
        $last = [int]$cs.Cells.Item($cs.Rows.Count, 1).End(-4162).Row
        $lc = [int]$cs.Cells.Item($cs.Rows.Count, 3).End(-4162).Row; $last = [Math]::Max($last, $lc)
        $r.rows = $last
        $v = $cs.Range("A1:C$last").Value2
        if ($leaf -ieq "Master P-Compilation.xlsx") {
          $n = 0; for ($i = 1; $i -le $last; $i++) { if ([string]$v[$i, 3] -ceq "admin" -or ([string]$v[$i, 3]).ToLowerInvariant() -eq "admin") { $n++ } }
          $S.expectedP = $n
        } else {
          for ($i = 1; $i -le $last; $i++) { if ("$($v[$i,3])" -ne "") { $hmSeen++; [void]$hm.Add((KeyOf $v[$i,1]) + "|" + (KeyOf $v[$i,2]) + "|" + (KeyOf $v[$i,3])) } }
        }
        $sw.Close($false)
        $r.ok = $true
        Log "SOURCE OK $leaf rows=$last lastSave=$($r.lastSave) age=$($r.ageHours)h by=$($r.author) open=$($r.openSeconds)s"
      } catch { $r.error = [string]$_.Exception.Message; Log "SOURCE FAIL $leaf : $($r.error)" }
      $S.sources += $r
    }
    if (@($S.sources | Where-Object { $_.file -match '(?i)holding|backouts' -and $_.ok }).Count -eq 2) { $S.expectedHM = $hm.Count }
    Log "PROBE expected p- rows=$($S.expectedP) Hold+Mod rows=$($S.expectedHM) (from $hmSeen non-blank source rows)"
    $S.ok = (@($S.sources | Where-Object { -not $_.ok }).Count -eq 0)
  }
  elseif ($phase -eq "update") {
    $probe = Get-Content -Raw -Path $env:LINKS_PROBE | ConvertFrom-Json
    $okFiles = @($probe.sources | Where-Object { $_.ok } | ForEach-Object { ([string]$_.file).ToLowerInvariant() })
    if ($ownExcel) {
      $wb = $xl.Workbooks.Open($env:WORKBOOK_PATH, 0, $false); if ($wb.ReadOnly) { throw "copy opened read-only" }
      $xl.Calculation = -4135
    } else {
      . (Join-Path $PSScriptRoot "pc2_excel_gate.ps1")
      Wait-PC2ExcelReady -Label "linked lists start" -LogPath $logPath
      if (-not $script:PC2Gate.Ok) { throw "Excel not ready / Test PC2 not open (READY gate) - nothing changed" }
      $xl = $script:PC2Gate.Excel; $wb = $script:PC2Gate.Workbook; Log "Attached to active Excel; using $($wb.FullName)"
    }
    $oldDA = $xl.DisplayAlerts; $oldAsk = $xl.AskToUpdateLinks
    Invoke-ComRetry { $xl.DisplayAlerts = $false; $xl.AskToUpdateLinks = $false; $null } "AlertsOff"
    $pS = $wb.Worksheets.Item("p-"); $hS = $wb.Worksheets.Item("Hold+Mod List")
    function Count-List($ws) {
      $a1 = $ws.Range("A1"); $n = 0; $err = 0; $spillErr = $null
      try { $sp = $a1.SpillingToRange; if ($null -ne $sp) { $n = [int]$sp.Rows.Count } } catch {}
      $t = [string]$a1.Text; if ($t.StartsWith("#")) { $spillErr = $t }
      if ($n -eq 0 -and -not $spillErr) { $n = [int]$ws.Cells.Item($ws.Rows.Count, 1).End(-4162).Row }
      $last = [Math]::Max($n, 1); $vals = $ws.Range("A1:C$last").Value2
      foreach ($x in $vals) { if ($x -is [int]) { $err++ } }
      $cLast = 0; try { $cLast = [int]$ws.Cells.Item($ws.Rows.Count, 3).End(-4162).Row } catch {}
      return [ordered]@{ rows = $n; errorCells = $err; spillError = $spillErr; cLast = $cLast }
    }
    $S.before = [ordered]@{ p = (Count-List $pS); hm = (Count-List $hS) }
    Log "BEFORE p- rows=$($S.before.p.rows) errors=$($S.before.p.errorCells) | Hold+Mod rows=$($S.before.hm.rows) errors=$($S.before.hm.errorCells)"
    $links = @($wb.LinkSources(1))
    foreach ($l in $links) {
      $leaf = (Leaf ([string]$l)).ToLowerInvariant()
      if ($okFiles -notcontains $leaf) { $S.skipped += [string]$l; $S.warnings += "source not probed OK, NOT updated (old values kept): $leaf"; Log "SKIP $leaf (probe did not pass)"; continue }
      $t0 = Get-Date
      Invoke-ComRetry { $wb.UpdateLink([string]$l, 1); $null } "UpdateLink $leaf"
      $S.updated += [string]$l; Log "UPDATED $leaf in $([Math]::Round(((Get-Date)-$t0).TotalSeconds,1))s"
    }
    Invoke-ComRetry { $pS.Calculate(); $hS.Calculate(); $null } "CalcLists"
    $S.after = [ordered]@{ p = (Count-List $pS); hm = (Count-List $hS) }
    Log "AFTER  p- rows=$($S.after.p.rows) errors=$($S.after.p.errorCells) | Hold+Mod rows=$($S.after.hm.rows) errors=$($S.after.hm.errorCells)"
    foreach ($k in "p", "hm") {
      $a = $S.after[$k]; $lab = if ($k -eq "p") { "p-" } else { "Hold+Mod List" }
      if ($a.spillError) { throw "$lab A1 shows $($a.spillError) after the update" }
      if ($a.errorCells -gt 0) { throw "$lab has $($a.errorCells) error cell(s) after the update" }
      if ($a.rows -lt 1) { throw "$lab is empty after the update" }
    }
    if ($S.after.p.cLast -lt $S.after.p.rows) { $S.warnings += "p- column C formulas stop at row $($S.after.p.cLast) but the list has $($S.after.p.rows) rows" }
    if ($probe.expectedP -ne $null -and [int]$probe.expectedP -ne [int]$S.after.p.rows) { $S.warnings += "p- has $($S.after.p.rows) rows, source says $($probe.expectedP)" }
    if ($probe.expectedHM -ne $null -and [Math]::Abs([int]$probe.expectedHM - [int]$S.after.hm.rows) -gt 5) { $S.warnings += "Hold+Mod List has $($S.after.hm.rows) rows, sources say about $($probe.expectedHM)" }
    Invoke-ComRetry { $xl.DisplayAlerts = $oldDA; $xl.AskToUpdateLinks = $oldAsk; $null } "AlertsBack"; $S.restoredAlerts = $true
    Log "DONE linked lists: updated $($S.updated.Count) of $($links.Count) source(s); p- $($S.before.p.rows) -> $($S.after.p.rows), Hold+Mod $($S.before.hm.rows) -> $($S.after.hm.rows), 0 error cells"
    $S.ok = $true
  } else { throw "LINKS_PHASE must be probe or update (got '$phase')" }
} catch {
  $S.error = [string]$_.Exception.Message; Log "ERROR: $($S.error)"
} finally {
  if (-not $ownExcel -and $xl -ne $null -and -not $S.restoredAlerts -and $oldDA -ne $null) { try { $xl.DisplayAlerts = $oldDA; $xl.AskToUpdateLinks = $oldAsk; $S.restoredAlerts = $true } catch {} }
  if ($ownExcel -and $xl -ne $null) {
    if ($wb -ne $null -and $env:LINKS_OWN_EXCEL -eq "1" -and $phase -eq "update") { try { $wb.Save(); Log "TEST COPY SAVED" } catch { Log "WARN test copy save failed: $($_.Exception.Message)" } }
    try { if ($wb -ne $null) { $wb.Close($false) } } catch {}
    try { $xl.Quit() } catch {}
    try { [Runtime.InteropServices.Marshal]::ReleaseComObject($xl) | Out-Null } catch {}
    Start-Sleep 3
    if ($ourPid -gt 0 -and (Get-Process -Id $ourPid -ErrorAction SilentlyContinue)) { Stop-Process -Id $ourPid -Force; Log "stopped our own Excel PID $ourPid" } else { Log "our Excel PID $ourPid exited" }
  }
  if ($outPath) { ($S | ConvertTo-Json -Depth 6) | Set-Content $outPath -Encoding UTF8 }
}
if ($S.ok) { exit 0 } else { exit 5 }

