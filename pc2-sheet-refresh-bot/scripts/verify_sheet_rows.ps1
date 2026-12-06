# Read-only post-paste check: the refreshed sheet's last data row matches the source row count.
# Env: VERIFY_SHEET_REGEX (sheet name regex), VERIFY_EXPECTED_ROWS (data rows in the source file),
#      VERIFY_LABEL. Last row = max End(xlUp) over columns A..C. Never writes, saves or Quits.
# Exit: 0 ok | 2 Excel/workbook not ready | 5 sheet not found | 6 row count mismatch
$ErrorActionPreference = "Stop"
$logPath = "C:\Users\<user>\Downloads\verify_sheet_rows_log.txt"
function Log($m) { $line = "$(Get-Date -Format o) $m"; Add-Content -Path $logPath -Value $line; Write-Output $line }
. (Join-Path $PSScriptRoot "pc2_excel_gate.ps1")
$label = if ($env:VERIFY_LABEL) { $env:VERIFY_LABEL } else { $env:VERIFY_SHEET_REGEX }
$expected = Get-PC2IntEnv "VERIFY_EXPECTED_ROWS" -1
Wait-PC2ExcelReady -Label "verify $label" -LogPath $logPath
if (-not $script:PC2Gate.Ok) { Log "FAIL target workbook not open (verify $label)"; exit 2 }
$wb = $script:PC2Gate.Workbook
$ws = $null
foreach ($s in @($wb.Worksheets)) { if ([string]$s.Name -match $env:VERIFY_SHEET_REGEX) { $ws = $s; break } }
if (-not $ws) { Log "VERIFY FAIL $label : no sheet matches '$($env:VERIFY_SHEET_REGEX)'"; exit 5 }
$last = 1
for ($c = 1; $c -le 3; $c++) {
  $r = $null
  for ($t = 1; $t -le 60 -and $null -eq $r; $t++) {
    try { $r = [int]$ws.Cells.Item($ws.Rows.Count, $c).End(-4162).Row } catch { Start-Sleep -Milliseconds 500 }
  }
  if ($r -gt $last) { $last = $r }
}
$dataRows = $last - 1
if ($env:VERIFY_SUMMARY) {
  try { ([ordered]@{ sheet = [string]$ws.Name; lastRow = $last; dataRows = $dataRows; expected = $expected } | ConvertTo-Json) | Set-Content -Path $env:VERIFY_SUMMARY -Encoding UTF8 } catch {}
}
if ($label -eq "BOB" -and $dataRows -ge 1) {
  # BOB's "PrivateCompany2" column must say PrivateCompany2 on every data row - blank = PrivateCompany2 loans read as Inhouse downstream.
  $pc2c = 0
  for ($c = 1; $c -le 80; $c++) {
    $h = [string]$ws.Cells.Item(1, $c).Text
    if (-not $h.Trim()) { break }
    if ($h.Trim().ToLowerInvariant() -eq "privatecompany2") { $pc2c = $c; break }
  }
  if ($pc2c -eq 0) { Log "VERIFY FAIL BOB : no 'PrivateCompany2' header column"; exit 7 }
  $rng = $ws.Range($ws.Cells.Item(2, $pc2c), $ws.Cells.Item($last, $pc2c))
  $n = $null
  for ($t = 1; $t -le 60 -and $null -eq $n; $t++) {
    # 0x800AC472 = Excel busy right after a paste; retry like the row-count read above
    try { $n = [int]$wb.Application.WorksheetFunction.CountIf($rng, "PrivateCompany2") } catch { Start-Sleep -Milliseconds 500 }
  }
  if ($null -eq $n) { Log "VERIFY FAIL BOB : could not read 'PrivateCompany2' column (Excel busy)"; exit 7 }
  if ($n -ne $dataRows) { Log "VERIFY FAIL BOB : 'PrivateCompany2' column $pc2c filled on $n of $dataRows rows"; exit 7 }
  Log "VERIFY OK BOB : 'PrivateCompany2' column $pc2c filled on all $dataRows rows"
}
if ($expected -lt 0) { Log "VERIFY $label : sheet '$($ws.Name)' has $dataRows data rows (no expected count given)"; exit 0 }
$tol = [Math]::Max(5, [int]($expected * 0.002))
$diff = [Math]::Abs($dataRows - $expected)
if ($diff -gt $tol) { Log "VERIFY FAIL $label : sheet '$($ws.Name)' has $dataRows data rows but the source has $expected (diff $diff > tolerance $tol)"; exit 6 }
Log "VERIFY OK $label : sheet '$($ws.Name)' has $dataRows data rows; source $expected (diff $diff)"
exit 0
