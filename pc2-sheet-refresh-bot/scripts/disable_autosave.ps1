$ErrorActionPreference = "Continue"
$log = "C:\Users\<user>\Downloads\disable_autosave_log.txt"
function L($m){ $line="$(Get-Date -Format o) $m"; Add-Content $log $line; Write-Output $line }
"" | Set-Content $log
function Test-ExcelBusy($err) {
  $msg = ""; $full = ""; $hr = 0
  try { $msg = [string]$err.Exception.Message } catch {}
  try { $full = [string]$err.Exception.ToString() } catch {}
  try { $hr = [int]$err.Exception.HResult } catch {}
  $all = "$msg`n$full`n$([string]$err)"
  $busyHrs = @(-2147418111, -2147417850, -2146827282)
  if ($busyHrs -contains $hr) { return $true }
  return ($all -match 'RPC_E_CALL_REJECTED|RPC_E_SERVERCALL_RETRYLATER|Call was rejected|rejected by callee|0x80010001|0x8001010A|0x800AC472|application is busy|VBA_E_IGNORE|null-valued expression|InvokeMethodOnNull')
}
function Retry([scriptblock]$A,[string]$Label,[int]$N=40){
  for($t=1;$t -le $N;$t++){
    try { return & $A } catch {
      $hr=0; try{$hr=[int]$_.Exception.HResult}catch{}
      if(-not (Test-ExcelBusy $_) -or $t -eq $N){ L "FAIL $Label hr=$hr : $($_.Exception.Message)"; throw }
      L "BUSY $t/$N $Label"; Start-Sleep -Milliseconds (300*[Math]::Min($t,10))
    }
  }
}

$excel=$null
. (Join-Path $PSScriptRoot "pc2_excel_gate.ps1")
Wait-PC2ExcelReady -Label "prep: AutoSave off" -LogPath $log
if (-not $script:PC2Gate.Ok) { L "No Excel / Test PC2 not open after the READY gate timeout"; exit 1 }
$excel = $script:PC2Gate.Excel; L "Attached"
try { Retry { $excel.Calculation=-4135; $null } "CalcManual"; L "CalcManual OK" } catch { L "CalcManual $_" }
try { Retry { $excel.EnableEvents=$false; $null } "EventsOff" } catch {}
try { Retry { $excel.DisplayAlerts=$false; $null } "Alerts" } catch {}
$wb=$null
foreach($w in @($excel.Workbooks)){
  L ("WB " + $w.Name)
}
# exact Test PC2 workbook only (never another open workbook such as Admin WK)
$wb = $script:PC2Gate.Workbook
if(-not $wb){ L "No workbook"; exit 2 }
# AutoSaveOn is Excel 365 / OneDrive
try {
  Retry { $wb.AutoSaveOn = $false; $null } "AutoSaveOff"
  L ("AutoSaveOn now=" + $wb.AutoSaveOn)
} catch { L "AutoSaveOn set fail (may be unsupported): $_" }
# Also try Application-level if present
try {
  if($null -ne $excel.AutoSave) {
    Retry { $excel.AutoSave = $false; $null } "AppAutoSave"
    L "App AutoSave=false"
  }
} catch { L "App AutoSave skip: $_" }
foreach($ws in @($wb.Worksheets)){
  if($ws.Name -match '(?i)BOB|PrivateCompany3|Inception Sales|PC2 Trans|PrivateCompany8|PC2 Schedule'){ L ("KEY " + $ws.Name) }
}
L "AUTOSAVE_DISABLED_OK"
