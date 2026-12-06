# PC2 Sheet Refresh Bot - filter guard (added 2026-10-23, Owner: "Just number 1").
# Why: on 10/22 the Inception Sales tab had an AutoFilter left on (Effective Date = 10/19, 180,343 rows hidden).
# Pasting 5,000-row Value2 blocks into a filtered sheet wrote wrong values into the visible rows
# (loan <LOAN_ID> repeated hundreds of times, 502 contracts missing). So before ANY paste/fill on a refresh sheet:
#   * sheet AutoFilter or Advanced filter in effect (Worksheet.FilterMode) -> Worksheet.ShowAllData()
#   * Excel table (ListObject) filters in effect (ListObject.AutoFilter.FilterMode) -> ListObject.AutoFilter.ShowAllData()
#   * then re-check; if anything is still filtered the caller must NOT paste (fail closed).
# The filter dropdown buttons stay (only the criteria / hidden filtered rows are cleared). Never saves, never closes.
# Dot-source this file; it defines functions only. Usage:
#   . (Join-Path $PSScriptRoot "pc2_filter_guard.ps1")
#   Assert-PC2SheetUnfiltered -Sheet $ws -LogFn ${function:Log}     # throws "FILTER_FAIL ..." when it can't clear

function Invoke-PC2FilterCom([scriptblock]$Action, [string]$Label, [int]$MaxTries = 40) {
  for ($t = 1; $t -le $MaxTries; $t++) {
    try { return (& $Action) } catch {
      $all = ""; $hr = 0
      try { $all = [string]$_.Exception.ToString() } catch {}
      try { $hr = [int]$_.Exception.HResult } catch {}
      $busy = (@(-2147418111, -2147417850) -contains $hr) -or ($all -match 'RPC_E_CALL_REJECTED|RETRYLATER|Call was rejected|rejected by callee|0x80010001|0x8001010A|0x800AC472')
      if (-not $busy -or $t -eq $MaxTries) { throw }
      Start-Sleep -Milliseconds (300 * [Math]::Min($t, 10))
    }
  }
}

function Get-PC2FilterState($Sheet) {
  # Returns @{ SheetFiltered = bool; Kind = "AutoFilter"|"Advanced filter"|""; Range = ""; Tables = @(@{Name; Obj} still filtered) }
  $st = @{ SheetFiltered = $false; Kind = ""; Range = ""; Tables = @() }
  # PowerShell turns a failing property read into $null (no exception), so $null = "could not read" -> fail closed.
  $fm = Invoke-PC2FilterCom { $Sheet.FilterMode } "FilterMode"
  if ($null -eq $fm) { throw "FilterMode could not be read" }
  $st.SheetFiltered = [bool]$fm
  if ($st.SheetFiltered) {
    $afm = $false; try { $afm = [bool](Invoke-PC2FilterCom { $Sheet.AutoFilterMode } "AutoFilterMode") } catch {}
    $afOn = $false
    if ($afm) { try { $afOn = [bool](Invoke-PC2FilterCom { $Sheet.AutoFilter.FilterMode } "AutoFilter.FilterMode") } catch {} }
    $st.Kind = if ($afOn) { "AutoFilter" } else { "Advanced filter" }
    if ($afOn) { try { $st.Range = [string](Invoke-PC2FilterCom { $Sheet.AutoFilter.Range.Address(0, 0) } "AutoFilter.Range") } catch {} }
  }
  # Excel tables: walk ListObjects by index (Count / Item(i)) so nothing depends on how PowerShell enumerates COM collections
  $n = 0
  try { $n = [int](Invoke-PC2FilterCom { $Sheet.ListObjects.Count } "ListObjects.Count") } catch { $n = 0 }
  for ($i = 1; $i -le $n; $i++) {
    $lo = Invoke-PC2FilterCom { $Sheet.ListObjects.Item($i) } "ListObjects.Item($i)"
    if ($null -eq $lo) { continue }
    $af = $null; try { $af = Invoke-PC2FilterCom { $lo.AutoFilter } "ListObject.AutoFilter" } catch { $af = $null }
    if ($null -eq $af) { continue }   # table with its filter buttons turned off - cannot be filtered
    $on = Invoke-PC2FilterCom { $af.FilterMode } "ListObject.FilterMode"
    if ($null -eq $on) { throw "table '$([string]$lo.Name)' FilterMode could not be read" }
    $on = [bool]$on
    if ($on) { $st.Tables += ,@{ Name = [string]$lo.Name; Obj = $lo } }
  }
  if ($st.SheetFiltered -and $st.Kind -eq "Advanced filter" -and $st.Tables.Count -gt 0) { $st.Kind = "table filter" }   # a filtered table also sets sheet FilterMode
  return $st
}

function Clear-PC2SheetFilters {
  param($Sheet, [scriptblock]$LogFn = $null)
  $say = { param($m) if ($LogFn) { & $LogFn $m | ForEach-Object { Write-Host $_ } } else { Write-Host $m } }
  $name = ""; try { $name = [string]$Sheet.Name } catch {}
  $res = @{ Ok = $false; Sheet = $name; HadFilter = $false; Cleared = @(); Reason = "" }
  try {
    $before = Get-PC2FilterState $Sheet
    if (-not $before.SheetFiltered -and $before.Tables.Count -eq 0) {
      & $say "FILTER_CHECK: '$name' has no filter on - nothing to clear"
      $res.Ok = $true; return $res
    }
    $res.HadFilter = $true
    if ($before.SheetFiltered) {
      $where = if ($before.Range) { " on $($before.Range)" } else { "" }
      & $say "FILTER_FOUND: '$name' had an $($before.Kind)$where hiding rows - clearing it before pasting (ShowAllData)"
      try { Invoke-PC2FilterCom { $Sheet.ShowAllData() | Out-Null; $null } "ShowAllData" | Out-Null; $res.Cleared += "sheet $($before.Kind)" }
      catch { & $say "FILTER_WARN: '$name' ShowAllData error: $($_.Exception.Message)" }
    }
    foreach ($tb in $before.Tables) {
      $tn = $tb.Name; $lo = $tb.Obj
      & $say "FILTER_FOUND: '$name' table '$tn' had a filter on - clearing it before pasting"
      try {
        Invoke-PC2FilterCom { $lo.AutoFilter.ShowAllData() | Out-Null; $null } "Table ShowAllData" | Out-Null
        $res.Cleared += "table $tn"
      } catch { & $say "FILTER_WARN: '$name' table '$tn' ShowAllData error: $($_.Exception.Message)" }
    }
    $after = Get-PC2FilterState $Sheet
    if ($after.SheetFiltered -or $after.Tables.Count -gt 0) {
      $left = @(); if ($after.SheetFiltered) { $left += "sheet $($after.Kind)" }; foreach ($tb in $after.Tables) { $left += "table $($tb.Name)" }
      $res.Reason = "FILTER_FAIL: '$name' is still filtered after trying to clear it ($($left -join ', ')) - NOT pasting. Clear the filter in Excel (Data > Clear) and rerun."
      & $say $res.Reason
      return $res
    }
    & $say "FILTER_CLEARED: '$name' filter cleared ($($res.Cleared -join ', ')); verified FilterMode is off - all rows visible, safe to paste"
    $res.Ok = $true; return $res
  } catch {
    $res.Reason = "FILTER_FAIL: '$name' could not check/clear its filter ($($_.Exception.Message)) - NOT pasting."
    & $say $res.Reason
    return $res
  }
}

function Assert-PC2SheetUnfiltered {
  param($Sheet, [scriptblock]$LogFn = $null)
  $r = Clear-PC2SheetFilters -Sheet $Sheet -LogFn $LogFn
  if (-not $r.Ok) { throw $r.Reason }
  return $r
}
