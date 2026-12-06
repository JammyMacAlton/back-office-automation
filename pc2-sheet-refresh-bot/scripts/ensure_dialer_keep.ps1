# Ensure BOB BD/BE (Cancel Lookup / Cancel Reason Check) are present and filled to the data
# last row, and that 'PC2 1 + Dialer'!A2 filters BA:BC for "1+ pay DPD" * BB="Keep".
# Never Saves. Called from final_save() BEFORE CalculateFull + Cron fit so the Keep spill
# height is what gets fitted. 2026-11-11 (Owner): refresh must keep this column and filter.
# 2026-11-20 (Owner OK t3547s10926, Ops Lead's change): the dialer Keep filter is now BOB BB="Keep"
#   (BB = Keep only when BE Cancel Reason Check AND BG Scheduled Check are both Keep). The old
#   BE="Keep" filter is no longer the approved form and is rewritten to BB. 'PC2 1 + Dialer'!A2 and
#   '0 Pay PC2'!A2 both filter on BB. Also fits (fill/trim, row-2 formula, relative AutoFill, never
#   hardcoded, never spill formulas) BOB BB/BF/BG and the PC2 Schedule formula columns (H Date Fix)
#   to their column-A data rows.
$ErrorActionPreference = "Stop"
$logPath = if ($env:ENSURE_KEEP_LOG) { $env:ENSURE_KEEP_LOG } else { "C:\Users\<user>\Downloads\ensure_dialer_keep_log.txt" }
$summaryPath = if ($env:ENSURE_KEEP_SUMMARY) { $env:ENSURE_KEEP_SUMMARY } else { "C:\Users\<user>\Downloads\ensure_dialer_keep_summary.json" }

function Log($m) {
  $line = "$(Get-Date -Format o) $m"
  try { Add-Content -Path $logPath -Value $line -ErrorAction SilentlyContinue } catch {}
  Write-Host $line   # Write-Host (not Write-Output) so Log inside Invoke-EnsureKeep never pollutes its return value
}

function Get-A2WithKeep([string]$formula, [string]$bobName, [string]$status = '1+ pay DPD') {
  # Returns the BB="Keep" formula to use, or $null if $formula is not a known FILTER form.
  # Known forms: already BB="Keep" (left alone), no Keep, or the old BE="Keep" (rewritten to BB).
  if ([string]::IsNullOrWhiteSpace($formula)) { return $null }
  $st = [regex]::Escape($status)
  $hasBB = $formula -match '!BB:BB="Keep"'
  $hasBE = $formula -match '!BE:BE="Keep"'
  if ($hasBB -and -not $hasBE) { return $formula }
  $m = [regex]::Match($formula, '(?i)^=FILTER\(''([^'']+)''!BA:BC,\(''([^'']+)''!BA:BA="(' + $st + ')"\)(\*\(''([^'']+)''!BE:BE="Keep"\))?,"No matches"\)$')
  if (-not $m.Success) { return $null }
  $n = if ($bobName) { $bobName } else { $m.Groups[1].Value }
  $s = $m.Groups[3].Value
  return ('=FILTER(''{0}''!BA:BC,(''{0}''!BA:BA="{1}")*(''{0}''!BB:BB="Keep"),"No matches")' -f $n, $s)
}

$DynRegex = '(?i)\b(FILTER|VSTACK|HSTACK|SORT|SORTBY|UNIQUE|SEQUENCE|RANDARRAY|TOCOL|TOROW|WRAPROWS|WRAPCOLS|CHOOSEROWS|CHOOSECOLS|TAKE|DROP|EXPAND|TEXTSPLIT|MAP|BYROW|BYCOL|SCAN|REDUCE|MAKEARRAY)\s*\('
function Test-SpillCell($cell) {
  try { if ([bool]$cell.HasSpill) { return $true } } catch {}
  try { $p = $cell.SpillParent; if ($null -ne $p) { return $true } } catch {}
  $f2 = ""; try { $f2 = [string]$cell.Formula2 } catch {}
  return ($f2 -match $DynRegex)
}

function Sync-FormulaColumn($ws, [int]$col, [int]$last, [string]$label) {
  # Drag the EXISTING row-2 formula (relative AutoFill) to $last and clear formulas below. Never hardcodes,
  # never copies a spill / dynamic-array formula. Throws if row 2 has no formula.
  $c2 = $ws.Cells.Item(2, $col)
  if (-not [bool]$c2.HasFormula) { throw "$label row-2 formula is missing on '$($ws.Name)' - not hardcoding a replacement" }
  if (Test-SpillCell $c2) { throw "$label row 2 on '$($ws.Name)' is a spill/dynamic-array formula - not copied" }
  $lastF = [int]$ws.Cells.Item($ws.Rows.Count, $col).End(-4162).Row
  $fCount = 0
  try { $fCount = [int]$ws.Range($ws.Cells.Item(2, $col), $ws.Cells.Item($last, $col)).SpecialCells(-4123).Count } catch { $fCount = 0 }
  $action = 'ok'
  if (-not ($lastF -eq $last -and $fCount -eq ($last - 1))) {
    if ($last -gt 2) { $c2.AutoFill($ws.Range($ws.Cells.Item(2, $col), $ws.Cells.Item($last, $col)), 0) | Out-Null }
    $action = 'filled'
  }
  $nowLast = [int]$ws.Cells.Item($ws.Rows.Count, $col).End(-4162).Row
  if ($nowLast -gt $last) {
    $ws.Range($ws.Cells.Item($last + 1, $col), $ws.Cells.Item($nowLast, $col)).ClearContents() | Out-Null
    $action = if ($action -eq 'filled') { 'filled+trimmed' } else { 'trimmed' }
  }
  return [ordered]@{ col = $label; action = $action; before = $lastF; formulas_before = $fCount; after = $last }
}

function Invoke-EnsureKeep($wb) {
  # Core logic (no Save, no Calculate). Returns a summary; throws on a blocking problem.
  $r = [ordered]@{ actions = @(); warnings = @(); fits = @(); a2_before = ''; a2_after = ''; zero_a2_before = ''; zero_a2_after = ''; bob = ''; last_row = 0; schedule = ''; schedule_last = 0 }
  $bob = $null; $pc2 = $null; $inc = $null; $zero = $null; $sch = $null
  foreach ($ws in @($wb.Worksheets)) {
    if ($ws.Name -match '(?i)^BOB(\b|\s*-|$)') { $bob = $ws }
    if ($ws.Name -eq 'PC2 1 + Dialer') { $pc2 = $ws }
    if ($ws.Name -eq '0 Pay PC2') { $zero = $ws }
    if ($ws.Name -match '(?i)^Inception\s+Sales') { $inc = $ws }
    if ($ws.Name -match '(?i)^PC2\s*Schedule') { $sch = $ws }
  }
  if (-not $bob) { throw 'No BOB sheet found' }
  if (-not $pc2) { throw "Sheet 'PC2 1 + Dialer' not found" }
  if (-not $inc) { throw 'No Inception Sales sheet found (BD Cancel Lookup needs it)' }
  $r.bob = $bob.Name
  $last = [int]$bob.Cells($bob.Rows.Count, 1).End(-4162).Row
  $r.last_row = $last
  if ($last -lt 2) { throw "BOB last data row is $last" }
  Log ("Sheet BOB='{0}' Inception='{1}' lastA={2}" -f $bob.Name, $inc.Name, $last)

  $bdHeader = 'Cancel Lookup'
  $beHeader = 'Cancel Reason Check'
  $bdWant = ('=XLOOKUP(BC2,''{0}''!AK:AK,''{0}''!AH:AH,"",0)' -f $inc.Name)
  $beWant = '=IF(OR(BD2=0,BD2="",BD2="Non Payment"),"Keep","Delete")'

  $bdH = [string]$bob.Range('BD1').Text
  $bdF = [string]$bob.Range('BD2').Formula
  $beH = [string]$bob.Range('BE1').Text
  $beF = [string]$bob.Range('BE2').Formula
  $bdLast = [int]$bob.Cells($bob.Rows.Count, 56).End(-4162).Row
  $beLast = [int]$bob.Cells($bob.Rows.Count, 57).End(-4162).Row

  $needBd = -not ($bdF -match '^=') -or ($bdLast -lt $last)
  $needBe = -not ($beF -match '^=') -or ($beLast -lt $last)

  if ($needBd) {
    $bob.Range('BD1').Value2 = $bdHeader
    $bob.Range('BD2').Formula = $bdWant
    $bob.Range("BD2:BD$last").FillDown() | Out-Null
    $orphan = [string]$bob.Range("BD$($last+1)").Formula
    if ($orphan) { $bob.Range("BD$($last+1)").ClearContents() | Out-Null }
    $r.actions += "restored BD $bdHeader filled to row $last"
    Log "Restored BD ($bdHeader) formula and filled to row $last"
  } else {
    if (-not $bdH) { $bob.Range('BD1').Value2 = $bdHeader; $r.actions += 'wrote missing BD header' }
    if ($bdLast -gt $last) {
      $bob.Range("BD$($last+1):BD$bdLast").ClearContents() | Out-Null
      $r.actions += "trimmed BD orphan formulas below row $last"
    }
    Log "BD already present (last=$bdLast)"
  }

  if ($needBe) {
    $bob.Range('BE1').Value2 = $beHeader
    $bob.Range('BE2').Formula = $beWant
    $bob.Range("BE2:BE$last").FillDown() | Out-Null
    $orphan = [string]$bob.Range("BE$($last+1)").Formula
    if ($orphan) { $bob.Range("BE$($last+1)").ClearContents() | Out-Null }
    $r.actions += "restored BE $beHeader filled to row $last"
    Log "Restored BE ($beHeader) formula and filled to row $last"
  } else {
    if (-not $beH) { $bob.Range('BE1').Value2 = $beHeader; $r.actions += 'wrote missing BE header' }
    if ($beLast -gt $last) {
      $bob.Range("BE$($last+1):BE$beLast").ClearContents() | Out-Null
      $r.actions += "trimmed BE orphan formulas below row $last"
    }
    Log "BE already present (last=$beLast)"
  }

  # 2026-11-20 Ops Lead/Owner: BF Scheduled Payment, BG Scheduled Check, BB Final Status (Dialer) = BE & BG Keep.
  foreach ($pair in @(@('BF', 58, 'Scheduled Payment'), @('BG', 59, 'Scheduled Check'), @('BB', 54, ''))) {
    $fit = Sync-FormulaColumn $bob $pair[1] $last ("BOB " + $pair[0])
    $r.fits += ,$fit
    if ($fit.action -ne 'ok') { $r.actions += "BOB $($pair[0]) $($fit.action) to row $last" }
    Log ("BOB {0}: {1} (formulas were to row {2}, count {3}; data to {4})" -f $pair[0], $fit.action, $fit.before, $fit.formulas_before, $last)
    if ($pair[2] -and ([string]$bob.Range("$($pair[0])1").Text) -ne $pair[2]) { $r.warnings += "BOB $($pair[0])1 header is '$([string]$bob.Range("$($pair[0])1").Text)' (expected '$($pair[2])')" }
  }
  $bb2 = [string]$bob.Range('BB2').Formula
  if (-not ($bb2 -match 'BE2="Keep"' -and $bb2 -match 'BG2="Keep"')) { $r.warnings += "BOB BB2 no longer checks BE2 and BG2 Keep: $bb2" }

  # PC2 Schedule: values A-G, formula columns (H Date Fix) right of it fitted to column-A data rows.
  if ($sch) {
    $r.schedule = $sch.Name
    $sLast = [int]$sch.Cells($sch.Rows.Count, 1).End(-4162).Row
    $r.schedule_last = $sLast
    if ($sLast -ge 2) {
      for ($c = 8; $c -le 40; $c++) {
        $cell = $sch.Cells.Item(2, $c)
        if (-not [bool]$cell.HasFormula) { continue }
        if (Test-SpillCell $cell) { Log "PC2 Schedule col $c is a spill formula - NOT copied"; continue }
        $fit = Sync-FormulaColumn $sch $c $sLast ("PC2 Schedule col $c")
        $r.fits += ,$fit
        if ($fit.action -ne 'ok') { $r.actions += "PC2 Schedule col $c $($fit.action) to row $sLast" }
        Log ("PC2 Schedule col {0}: {1} (formulas were to row {2}; data to {3})" -f $c, $fit.action, $fit.before, $sLast)
      }
    }
  } else { $r.warnings += 'PC2 Schedule sheet not found' }

  $a2 = [string]$pc2.Range('A2').Formula
  $r.a2_before = $a2
  $newA2 = Get-A2WithKeep $a2 $bob.Name '1+ pay DPD'
  if (-not $newA2) {
    throw "PC2 1 + Dialer!A2 is not the known FILTER(BA:BC, BA=""1+ pay DPD"") form, so the BB Keep filter was not applied. A2=$a2"
  }
  if ($newA2 -cne $a2) {
    $pc2.Range('A2').Formula2 = $newA2
    $r.actions += 'set PC2 1 + Dialer!A2 BB Keep filter'
    Log "Wrote PC2 1 + Dialer A2 BB Keep filter: $newA2"
  } else {
    Log 'PC2 1 + Dialer A2 already has the BB="Keep" filter'
  }
  $r.a2_after = [string]$pc2.Range('A2').Formula
  if ($r.a2_after -notmatch '!BB:BB="Keep"' -or $r.a2_after -match '!BE:BE="Keep"') { throw "PC2 1 + Dialer A2 is not the BB=""Keep"" form after write: $($r.a2_after)" }

  # 0 Pay PC2: same BB filter. Unknown form = warning only (never blocks the Save).
  if ($zero) {
    $z = [string]$zero.Range('A2').Formula
    $r.zero_a2_before = $z
    $newZ = Get-A2WithKeep $z $bob.Name '0 Pay Due'
    if (-not $newZ) { $r.warnings += "0 Pay PC2!A2 is not the known FILTER(BA:BC, BA=""0 Pay Due"") form - BB Keep not applied. A2=$z" }
    elseif ($newZ -cne $z) {
      $zero.Range('A2').Formula2 = $newZ
      $r.actions += 'set 0 Pay PC2!A2 BB Keep filter'
      Log "Wrote 0 Pay PC2 A2 BB Keep filter: $newZ"
    } else { Log '0 Pay PC2 A2 already has the BB="Keep" filter' }
    $r.zero_a2_after = [string]$zero.Range('A2').Formula
  } else { $r.warnings += "Sheet '0 Pay PC2' not found" }
  foreach ($w in $r.warnings) { Log "WARN $w" }
  return $r
}

if ($env:ENSURE_KEEP_LIB -eq '1') { return }   # dot-sourced by tests: functions only

if ($env:ENSURE_KEEP_SELFTEST -eq '1' -or ($args.Count -ge 1 -and $args[0] -eq 'selftest')) {
  $fails = 0
  function Expect($got, $want, $label) {
    if ($got -cne $want) { Write-Output "FAIL $label`n  got : $got`n  want: $want"; $script:fails++ }
    else { Write-Output "OK $label" }
  }
  $noKeep = '=FILTER(''BOB - 11-11 8-41am''!BA:BC,(''BOB - 11-11 8-41am''!BA:BA="1+ pay DPD"),"No matches")'
  $oldBE = '=FILTER(''BOB - 11-11 8-41am''!BA:BC,(''BOB - 11-11 8-41am''!BA:BA="1+ pay DPD")*(''BOB - 11-11 8-41am''!BE:BE="Keep"),"No matches")'
  $withBB = '=FILTER(''BOB - 11-11 8-41am''!BA:BC,(''BOB - 11-11 8-41am''!BA:BA="1+ pay DPD")*(''BOB - 11-11 8-41am''!BB:BB="Keep"),"No matches")'
  $renamed = '=FILTER(''BOB - 11-11 12-21pm''!BA:BC,(''BOB - 11-11 12-21pm''!BA:BA="1+ pay DPD")*(''BOB - 11-11 12-21pm''!BB:BB="Keep"),"No matches")'
  $z0 = '=FILTER(''BOB - 11-20 10-25am''!BA:BC,(''BOB - 11-20 10-25am''!BA:BA="0 Pay Due"),"No matches")'
  $z0BB = '=FILTER(''BOB - 11-20 10-25am''!BA:BC,(''BOB - 11-20 10-25am''!BA:BA="0 Pay Due")*(''BOB - 11-20 10-25am''!BB:BB="Keep"),"No matches")'
  Expect (Get-A2WithKeep $noKeep 'BOB - 11-11 8-41am') $withBB 'adds BB Keep to the known no-Keep FILTER'
  Expect (Get-A2WithKeep $noKeep 'BOB - 11-11 12-21pm') $renamed 'uses the current BOB tab name'
  Expect (Get-A2WithKeep $withBB 'BOB - 11-11 12-21pm') $withBB 'leaves an existing BB Keep formula alone'
  Expect (Get-A2WithKeep $oldBE 'BOB - 11-11 8-41am') $withBB 'rewrites the old BE Keep filter to BB'
  Expect (Get-A2WithKeep $z0 'BOB - 11-20 10-25am' '0 Pay Due') $z0BB '0 Pay PC2: adds BB Keep'
  Expect (Get-A2WithKeep $z0BB 'BOB - 11-20 10-25am' '0 Pay Due') $z0BB '0 Pay PC2: leaves BB Keep alone'
  Expect (Get-A2WithKeep $z0.Replace('0 Pay Due','0 pay Due') 'BOB - 11-20 10-25am' '0 Pay Due') $z0BB.Replace('0 Pay Due','0 pay Due') '0 Pay PC2: status case kept'
  $nullGot = Get-A2WithKeep '=SUM(A1:A10)' 'BOB'
  if ($null -ne $nullGot) { Write-Output "FAIL unexpected formula should return null, got $nullGot"; $fails++ } else { Write-Output 'OK rejects an unknown formula' }
  $nullGot = Get-A2WithKeep $noKeep 'BOB' '0 Pay Due'
  if ($null -ne $nullGot) { Write-Output "FAIL wrong status should return null, got $nullGot"; $fails++ } else { Write-Output 'OK rejects a FILTER on a different status' }
  if ($fails -gt 0) { Write-Output "SELFTEST FAILED ($fails)"; exit 1 }
  Write-Output 'SELFTEST OK'
  exit 0
}

"" | Set-Content -Path $logPath -Encoding UTF8
$summary = [ordered]@{ ok = $false; saved = $null; saved_after = $null; actions = @(); warnings = @(); problems = @(); fits = @(); a2_before = ''; a2_after = ''; zero_a2_before = ''; zero_a2_after = ''; bob = ''; last_row = 0; schedule = ''; schedule_last = 0 }

function Write-Summary { try { ($summary | ConvertTo-Json -Depth 5) | Set-Content -Path $summaryPath -Encoding UTF8 } catch {} }

try {
  . (Join-Path $PSScriptRoot "pc2_excel_gate.ps1")
  Wait-PC2ExcelReady -Label "ensure dialer keep start" -LogPath $logPath
  if (-not $script:PC2Gate.Ok) { throw "Excel/Test PC2 not ready: $($script:PC2Gate.Reason)" }
  $excel = $script:PC2Gate.Excel
  $wb = $script:PC2Gate.Workbook
  $summary.saved = [bool]$wb.Saved
  $res = Invoke-EnsureKeep $wb
  foreach ($k in @($res.Keys)) { $summary[$k] = $res[$k] }
  $summary.saved_after = [bool]$wb.Saved
  $summary.ok = $true
  Write-Summary
  Log ("ENSURE_KEEP_OK actions=[{0}] warnings={1} savedBefore={2} savedAfter={3} (no Save)" -f ($summary.actions -join '; '), @($summary.warnings).Count, $summary.saved, $summary.saved_after)
  exit 0
} catch {
  $summary.problems += $_.Exception.Message
  $summary.ok = $false
  Write-Summary
  Log "ENSURE_KEEP_FAIL $($_.Exception.Message)"
  exit 1
}
