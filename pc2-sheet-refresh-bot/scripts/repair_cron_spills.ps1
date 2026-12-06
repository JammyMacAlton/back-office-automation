# One-off repair: Cron/Dialer sheets whose A2 dynamic-array formula was copied down col A.
# Restores a single spilling A2 (no implicit-intersection @), clears copies, refits dependent formula cols
# to the spill's last row. Calculates only these sheets. Never Saves, never Quits, never changes Calculation mode.
$ErrorActionPreference = "Stop"
$logPath = "C:\Users\<user>\Downloads\repair_cron_spills_log.txt"
$summaryPath = "C:\Users\<user>\Downloads\repair_cron_spills_summary.json"
function Log($m) { $line = "$(Get-Date -Format o) $m"; Add-Content -Path $logPath -Value $line; Write-Output $line }
"" | Set-Content -Path $logPath -Encoding UTF8

function Test-ExcelBusy($err) {
  $msg = ""; $full = ""; $hr = 0
  try { $msg = [string]$err.Exception.Message } catch {}
  try { $full = [string]$err.Exception.ToString() } catch {}
  try { $hr = [int]$err.Exception.HResult } catch {}
  $all = "$msg`n$full`n$([string]$err)"
  if (@(-2147418111, -2147417850, -2146827282) -contains $hr) { return $true }
  return ($all -match 'RPC_E_CALL_REJECTED|RPC_E_SERVERCALL_RETRYLATER|Call was rejected|rejected by callee|0x80010001|0x8001010A|0x800AC472|application is busy|VBA_E_IGNORE')
}
function Invoke-ComRetry([scriptblock]$Action, [string]$Label, [int]$MaxTries = 60) {
  for ($t = 1; $t -le $MaxTries; $t++) {
    try { $r = & $Action; return $r } catch {
      $hr = 0; try { $hr = [int]$_.Exception.HResult } catch {}
      if (-not (Test-ExcelBusy $_) -or $t -eq $MaxTries) { Log "COM FAIL on $Label try=$t hr=$hr msg=$($_.Exception.Message)"; throw }
      Log "BUSY retry $t/$MaxTries on $Label (hr=$hr)" | Out-Host
      Start-Sleep -Milliseconds (300 * [Math]::Min($t, 10))
    }
  }
}

$excel = [Runtime.InteropServices.Marshal]::GetActiveObject("Excel.Application")
$wb = $null; foreach ($w in @($excel.Workbooks)) { if ($w.Name -eq "Test PC2 COl Cron and Dialer for BOT.xlsx") { $wb = $w } }
if (-not $wb) { throw "Test PC2 workbook not open" }
Log "Attached. Calculation=$($excel.Calculation) Saved=$($wb.Saved)"

# sheet => dependent formula columns (from read-only inventory 2026-10-07 2:3x pm)
$plan = [ordered]@{
  "P Cron"            = @(2,3)
  "privatecompany2 Cron"        = @(4,5)
  "Auth Inhouse Cron" = @(2,3)
  "Auth Cron"         = @(4,5,6)
  "PC2 1 + Dialer"     = @(4,5,6,7,8,9,10,11,12,13,14,15)
  "PrivateCompany3 1+"          = @(2,3,4,5,6,7,8,9,10,11,12,13)
}
$results = @()

function ErrCount($ws, $r1, $c1, $r2, $c2) {
  try { return [int](Invoke-ComRetry { $ws.Range($ws.Cells.Item($r1,$c1), $ws.Cells.Item($r2,$c2)).SpecialCells(-4123, 16).Count } "ErrCount") } catch { return 0 }
}

foreach ($name in $plan.Keys) {
  $res = [ordered]@{ sheet = $name; ok = $false }
  try {
    $ws = Invoke-ComRetry { $wb.Worksheets.Item($name) } "Sheet $name"
    $depCols = $plan[$name]
    $orig = [string](Invoke-ComRetry { $ws.Cells.Item(2,1).Formula2 } "$name-A2F2")
    $new = $orig
    if ($new.StartsWith("=@")) { $new = "=" + $new.Substring(2) }
    if ($new -notmatch '(?i)^=\s*(FILTER|VSTACK)\(') { throw "A2 is not a FILTER/VSTACK formula - skipping (intent unclear): $orig" }
    $res.a2Before = $orig; $res.a2Written = $new
    $oldALast = [int](Invoke-ComRetry { $ws.Cells.Item($ws.Rows.Count,1).End(-4162).Row } "$name-ALast")
    $res.oldColALast = $oldALast
    $oldDep = @{}; foreach ($c in $depCols) { $oldDep["$c"] = [int](Invoke-ComRetry { $ws.Cells.Item($ws.Rows.Count,$c).End(-4162).Row } "$name-DepLast$c") }
    Log "$name : A2 before = $($orig -replace "`r?`n",' ')"
    Log "$name : A2 write  = $($new -replace "`r?`n",' ')  oldALast=$oldALast"

    $hadSpill = [bool](Invoke-ComRetry { $ws.Cells.Item(2,1).HasSpill } "$name-HasSpill0")
    $a3HasF = [bool](Invoke-ComRetry { $ws.Cells.Item(3,1).HasFormula } "$name-A3HasF")
    if ($a3HasF -or -not $hadSpill -or $orig -ne $new) {
      if ($oldALast -ge 3) {
        Invoke-ComRetry { $ws.Range($ws.Cells.Item(3,1), $ws.Cells.Item($oldALast,1)).ClearContents() | Out-Null; $null } "$name-ClearA"
        Log "$name : cleared A3:A$oldALast"
      }
      Invoke-ComRetry { $ws.Cells.Item(2,1).Formula2 = $new; $null } "$name-SetA2"
    } else {
      Log "$name : A2 already a single spill, no col-A change"
    }
    Invoke-ComRetry { $ws.Calculate(); $null } "$name-Calc1"

    $a2Text = [string](Invoke-ComRetry { $ws.Cells.Item(2,1).Text } "$name-A2Text")
    $spill = [bool](Invoke-ComRetry { $ws.Cells.Item(2,1).HasSpill } "$name-HasSpill")
    if ($a2Text -eq "#SPILL!") { throw "A2 shows #SPILL! after repair" }
    $rows = 1; $width = 1
    if ($spill) {
      $rows = [int](Invoke-ComRetry { $ws.Cells.Item(2,1).SpillingToRange.Rows.Count } "$name-SpillRows")
      $width = [int](Invoke-ComRetry { $ws.Cells.Item(2,1).SpillingToRange.Columns.Count } "$name-SpillCols")
    }
    $spillLast = 1 + $rows
    $res.spillRows = $rows; $res.spillWidth = $width; $res.spillLastRow = $spillLast
    $sample = @(2..([Math]::Min(51, $spillLast)) | ForEach-Object { [string]$ws.Cells.Item($_, [Math]::Min($width,3)).Text })
    $res.sampleFirst5 = @($sample | Select-Object -First 5)
    $res.distinctInFirst50 = @($sample | Sort-Object -Unique).Count
    Log "$name : spill rows=$rows width=$width lastRow=$spillLast distinct(first50, key col)=$($res.distinctInFirst50) sample=$($res.sampleFirst5 -join ' | ')"

    $depOut = @()
    foreach ($c in $depCols) {
      if ($c -le $width) { throw "Dependent col $c is inside spill width $width" }
      $tmpl = [string](Invoke-ComRetry { $ws.Cells.Item(2,$c).Formula2 } "$name-T$c")
      if (-not $tmpl.StartsWith("=")) { throw "Row-2 formula missing in col $c" }
      if ($spillLast -gt 2) {
        Invoke-ComRetry { $ws.Cells.Item(2,$c).AutoFill($ws.Range($ws.Cells.Item(2,$c), $ws.Cells.Item($spillLast,$c)), 0) | Out-Null; $null } "$name-Fill$c"
      }
      $nowLast = [int](Invoke-ComRetry { $ws.Cells.Item($ws.Rows.Count,$c).End(-4162).Row } "$name-NowLast$c")
      $trimTo = [Math]::Max($nowLast, $oldDep["$c"])
      if ($trimTo -gt $spillLast) {
        Invoke-ComRetry { $ws.Range($ws.Cells.Item($spillLast+1,$c), $ws.Cells.Item($trimTo,$c)).ClearContents() | Out-Null; $null } "$name-Trim$c"
      }
      $finalLast = [int](Invoke-ComRetry { $ws.Cells.Item($ws.Rows.Count,$c).End(-4162).Row } "$name-FinalLast$c")
      $depOut += [ordered]@{ col = $c; before = $oldDep["$c"]; after = $finalLast }
    }
    $res.dependents = $depOut
    Invoke-ComRetry { $ws.Calculate(); $null } "$name-Calc2"
    $lastCol = [Math]::Max($width, ($depCols | Measure-Object -Maximum).Maximum)
    $res.errorCells = ErrCount $ws 2 1 $spillLast $lastCol
    $res.spillErrors = [int](@(2..([Math]::Min(6,$spillLast)) | Where-Object { $ws.Cells.Item($_,1).Text -eq "#SPILL!" }).Count)
    $res.ok = $true
    Log "$name : DONE deps -> row $spillLast ($(($depOut | ForEach-Object { "c$($_.col):$($_.before)->$($_.after)" }) -join ', ')) errorCells=$($res.errorCells)"
  } catch {
    $res.error = [string]$_
    Log "$name : SKIPPED/FAILED $_"
  }
  $results += ,$res
}
Log "SKIP_SAVE (no Save) Calculation still=$($excel.Calculation) Saved=$($wb.Saved)"
($results | ConvertTo-Json -Depth 6) | Set-Content $summaryPath -Encoding UTF8
Log "REPAIR_DONE"
