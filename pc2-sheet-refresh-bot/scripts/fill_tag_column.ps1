# Fill / check a constant tag column on a Test PC2 sheet through Excel COM (BOB "PrivateCompany2" column found by header (AZ on 10-29), PrivateCompany3BOB BT="PrivateCompany3").
# TAG_MODE=fill  -> Calculation manual, writes TAG_VALUE on rows 2..last data row (last row = column A), 5,000-row chunks. Never Saves.
# TAG_MODE=check -> read-only; exit 4 if any data row is missing the tag. Never Saves, never closes anything.
$ErrorActionPreference = "Stop"
$sheetRx = $env:TAG_SHEET_REGEX; $col = $env:TAG_COL; $val = $env:TAG_VALUE
$mode = if ($env:TAG_MODE) { $env:TAG_MODE.ToLower() } else { "check" }
$summaryPath = $env:TAG_SUMMARY
$logPath = "C:\Users\<user>\Downloads\fill_tag_column_log.txt"
function Log($m) {
  $line = "$(Get-Date -Format o) [$mode $col=$val] $m"
  for ($t = 1; $t -le 8; $t++) { try { Add-Content -Path $logPath -Value $line -ErrorAction Stop; break } catch { Start-Sleep -Milliseconds (150 * $t) } }
  Write-Output $line
}
function Test-ExcelBusy($err) {
  $all = ""; $hr = 0
  try { $all = [string]$err.Exception.ToString() } catch {}
  try { $hr = [int]$err.Exception.HResult } catch {}
  if (@(-2147418111, -2147417850, -2146827282) -contains $hr) { return $true }
  return ($all -match 'RPC_E_CALL_REJECTED|RPC_E_SERVERCALL_RETRYLATER|Call was rejected|rejected by callee|0x80010001|0x8001010A|0x800AC472|application is busy|VBA_E_IGNORE')
}
function Invoke-ComRetry([scriptblock]$Action, [string]$Label, [int]$MaxTries = 60) {
  for ($t = 1; $t -le $MaxTries; $t++) {
    try { $r = & $Action; return $r } catch {
      if (-not (Test-ExcelBusy $_) -or $t -eq $MaxTries) { Log "COM FAIL on $Label try=$t msg=$($_.Exception.Message)"; throw }
      Start-Sleep -Milliseconds (300 * [Math]::Min($t, 10))
    }
  }
}
function Done($code, $msg, $extra) {
  $o = @{ ok = ($code -eq 0); mode = $mode; col = $col; value = $val; message = $msg }
  if ($extra) { foreach ($k in $extra.Keys) { $o[$k] = $extra[$k] } }
  if ($summaryPath) { ($o | ConvertTo-Json -Compress) | Set-Content -Path $summaryPath -Encoding UTF8 }
  Log "$msg (exit $code)"; exit $code
}
if (-not $sheetRx -or -not $col -or -not $val) { Done 9 "TAG_SHEET_REGEX, TAG_COL and TAG_VALUE are required" $null }

. (Join-Path $PSScriptRoot "pc2_excel_gate.ps1")
Wait-PC2ExcelReady -Label "tag $mode start" -LogPath $logPath
if (-not $script:PC2Gate.Ok) { Done 2 "FAIL Test PC2 not open / Excel not ready" $null }
$excel = $script:PC2Gate.Excel; $wb = $script:PC2Gate.Workbook

$ws = $null
foreach ($s in @($wb.Worksheets)) { if ([string]$s.Name -match $sheetRx) { $ws = $s; break } }
if (-not $ws) { Done 3 "FAIL sheet matching '$sheetRx' not found" $null }
. (Join-Path $PSScriptRoot "pc2_filter_guard.ps1")
if ($mode -eq "fill") {   # 2026-10-23 filter guard: clear filter or fail closed before writing the tag
  $fg = Clear-PC2SheetFilters -Sheet $ws -LogFn ${function:Log}
  if (-not $fg.Ok) { Done 6 $fg.Reason @{ sheet = [string]$ws.Name } }
}
$sheetName = [string]$ws.Name
# >>> tag-col-lookup (2026-10-29 Owner: a column inserted in BOB moved 'PrivateCompany2' from AX to AZ and the fixed letter would have
# overwritten 'Final Status'. With TAG_HEADER set the column is found by its row-1 header; 0 or 2+ matches = stop, nothing written.)
function Resolve-TagColumn($Sheet, [string]$Header, [string]$FallbackCol, [int]$MaxCols = 200) {
  if (-not $Header) { return @{ Ok = $true; ColNo = [int]$Sheet.Range("${FallbackCol}1").Column; Col = $FallbackCol; How = "fixed letter $FallbackCol" } }
  $want = $Header.Trim().ToLowerInvariant(); $hits = @()
  $vals = $Sheet.Range($Sheet.Cells.Item(1,1), $Sheet.Cells.Item(1,$MaxCols)).Value2
  for ($c = 1; $c -le $MaxCols; $c++) { if (([string]$vals[1,$c]).Trim().ToLowerInvariant() -eq $want) { $hits += $c } }
  if ($hits.Count -ne 1) { return @{ Ok = $false; Hits = $hits.Count; Reason = "header '$Header' found in $($hits.Count) columns of row 1 (need exactly 1)" } }
  $letter = ([string]$Sheet.Cells.Item(1,$hits[0]).Address($false,$false)) -replace '\d',''
  return @{ Ok = $true; ColNo = [int]$hits[0]; Col = $letter; How = "header '$Header'" }
}
# <<< tag-col-lookup
$hdr = [string]$env:TAG_HEADER
$tc = Invoke-ComRetry { Resolve-TagColumn $ws $hdr $col } "TagCol"
if (-not $tc.Ok) { Done 8 "FAIL ${sheetName}: $($tc.Reason) - nothing written" @{ sheet = $sheetName } }
if ($hdr -and $tc.Col -ne $col) { Log "NOTE header '$hdr' is in column $($tc.Col) (config col $col not used)" }
$col = [string]$tc.Col; $colNo = [int]$tc.ColNo
Log "Tag column ${col} on $sheetName via $($tc.How)"
$last = Invoke-ComRetry { [int]$ws.Cells.Item($ws.Rows.Count, 1).End(-4162).Row } "LastRowA"
$n = $last - 1
if ($n -lt 1) { Done 5 "FAIL $sheetName has no data rows in column A" @{ sheet = $sheetName } }

if ($mode -eq "fill") {
  $prevCalc = Invoke-ComRetry { [int]$excel.Calculation } "ReadCalc"
  Invoke-ComRetry { $excel.Calculation = -4135; $null } "CalcManual"
  $chunk = 5000
  for ($s0 = 0; $s0 -lt $n; $s0 += $chunk) {
    $len = [Math]::Min($chunk, $n - $s0)
    $arr = New-Object 'object[,]' $len, 1
    for ($i = 0; $i -lt $len; $i++) { $arr[$i,0] = $val }
    $r1 = 2 + $s0; $r2 = $r1 + $len - 1
    Invoke-ComRetry { $ws.Range($ws.Cells.Item($r1,$colNo), $ws.Cells.Item($r2,$colNo)).Value2 = $arr; $null } "Write $r1-$r2"
  }
  Log "Wrote $n rows on $sheetName ${col}2:${col}$last (Calculation left manual; was $prevCalc)"
}

# Verify (both modes): every data row 2..last must equal the tag
# (2026-10-13) Count matches inside Excel - reading Value2 back through Invoke-ComRetry unrolled the 2-D array and broke the [i,1] indexing.
$rng = $ws.Range($ws.Cells.Item(2,$colNo), $ws.Cells.Item($last,$colNo))
$ok = Invoke-ComRetry { [int]$excel.WorksheetFunction.CountIf($rng, $val) } "CountIf"
$missing = $n - $ok; $first = 0
if ($missing -gt 0) {
  for ($r = 2; $r -le $last; $r++) { if ([string]$ws.Cells.Item($r,$colNo).Value2 -ne $val) { $first = $r; break } }
}
$x = @{ sheet = $sheetName; rows = $n; last_row = $last; missing = $missing; first_missing_row = $first }
if ($missing -gt 0) { Done 4 "FAIL $sheetName ${col}: $missing of $n data rows missing '$val' (first row $first)" $x }
Done 0 "OK $sheetName ${col}: all $n data rows = '$val'" $x
