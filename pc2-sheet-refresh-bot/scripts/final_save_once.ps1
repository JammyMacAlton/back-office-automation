# Final Save of ONLY the Test PC2 workbook (never other open workbooks). Leaves AutoSave off. Never Quits Excel.
# Never writes formulas/values. Attaches to whatever Excel is running now (GetActiveObject; no pid assumptions).
# Order (hardened 2026-10-07 after Excel crashed inside Save):
#   1. wait CalculationState = xlDone (0) and Ready = True
#   2. ScreenUpdating / EnableEvents back on
#   3. settle PRE_SAVE_SETTLE_SECONDS (config run.pre_save_settle_seconds), re-check calc/Ready
#   4. SAFETY COPY: SaveCopyAs to a LOCAL non-OneDrive folder (keep last SAFETY_COPY_KEEP)
#   5. Save. RPC server died/disconnected = Excel crashed -> FATAL, no retry. A non-crash Save error
#      (co-author lock / upload conflict / Saved=False) is retried every 30s for up to 5 min
#   6. verify Saved = True
# Exit codes: 0 ok | 1 error / Saved=False | 2 no Excel / workbook not open
#            70 EXCEL CRASHED DURING SAVE (refreshed safety copy exists if logged)
#            71 EXCEL CRASHED DURING SAFETY COPY (no refreshed copy)
#            72 Excel crashed/disconnected before the safety copy
$ErrorActionPreference = "Stop"
$logPath = "C:\Users\<user>\Downloads\final_save_once_log.txt"
$summaryPath = if ($env:FINAL_SAVE_SUMMARY) { $env:FINAL_SAVE_SUMMARY } else { "C:\Users\<user>\Downloads\final_save_summary.json" }
$defaultSafetyDir = "C:\Users\<user>\Downloads\PC2bot_safety"
function Log($m) {
  $line = "$(Get-Date -Format o) $m"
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
function Get-IntEnv([string]$name, [int]$default) {
  $v = [Environment]::GetEnvironmentVariable($name)
  $n = 0
  if ($v -and [int]::TryParse($v.Trim(), [ref]$n)) { return $n }
  return $default
}
$settleSeconds = Get-IntEnv "PRE_SAVE_SETTLE_SECONDS" 60
# Save errors that are NOT a crash (file locked by a co-author, upload/merge conflict, "cannot access"):
# retry the Save every SAVE_RETRY_INTERVAL_SECONDS for up to SAVE_RETRY_WINDOW_SECONDS (safety copy already written)
$saveRetryWindow   = Get-IntEnv "SAVE_RETRY_WINDOW_SECONDS" 300
$saveRetryInterval = [Math]::Max(5, (Get-IntEnv "SAVE_RETRY_INTERVAL_SECONDS" 30))
$readyTimeout  = Get-IntEnv "READY_TIMEOUT_SECONDS" 900
$keepCopies    = [Math]::Max(1, (Get-IntEnv "SAFETY_COPY_KEEP" 3))
$safetyDir     = if ($env:SAFETY_COPY_DIR) { $env:SAFETY_COPY_DIR.Trim() } else { $defaultSafetyDir }
if ($safetyDir -match '(?i)OneDrive|SharePoint') {
  Log "WARN SAFETY_COPY_DIR '$safetyDir' is inside OneDrive; using local $defaultSafetyDir instead"
  $safetyDir = $defaultSafetyDir
}

$script:Summary = [ordered]@{
  ok = $false; exit_code = $null; phase = "start"; crashed = $false; message = ""
  workbook = $null; excel_pid = $null; safety_copy = $null; safety_copy_bytes = $null
  saved = $null; save_seconds = $null; started = (Get-Date -Format o)
}
function Write-Summary { try { ($script:Summary | ConvertTo-Json -Depth 4) | Set-Content -Path $summaryPath -Encoding UTF8 } catch {} }
$script:AlertsXl = $null; $script:AlertsWere = $true
function Finish([int]$code, [string]$msg) {
  # 2026-10-23 review fix #12: put Excel's DisplayAlerts back to what it was (Excel-wide: left off, the user's own unsaved
  # workbooks could close later without the "Save changes?" prompt). Every exit of this script passes through here.
  if ($script:AlertsXl -and -not $script:ExcelDead) {
    try { $script:AlertsXl.DisplayAlerts = $script:AlertsWere; Log "DisplayAlerts restored to $($script:AlertsWere)" } catch { Log "WARN DisplayAlerts not restored: $($_.Exception.Message)" }
  }
  $script:Summary.exit_code = $code; $script:Summary.message = $msg; $script:Summary.ok = ($code -eq 0)
  $script:Summary.finished = (Get-Date -Format o)
  Write-Summary
  exit $code
}

Add-Type -Namespace PC2Bot -Name Win -MemberDefinition '[DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(System.IntPtr hWnd, out uint pid);' -ErrorAction SilentlyContinue
$script:XlPid = 0
function Test-ExcelAlive { if ($script:XlPid -le 0) { return $true }; return [bool](Get-Process -Id $script:XlPid -ErrorAction SilentlyContinue) }

# Server died / disconnected: Excel crashed or its COM server is gone. Never retried.
# 0x800706BE RPC_S_CALL_FAILED, 0x800706BF RPC_S_CALL_FAILED_DNE, 0x80010108 RPC_E_DISCONNECTED, 0x800706BA RPC_S_SERVER_UNAVAILABLE
$DeadHrs = @(-2147023170, -2147023169, -2147417848, -2147023174)
function Test-ExcelDead($err) {
  $hr = 0; $all = ""
  try { $hr = [int]$err.Exception.HResult } catch {}
  try { $all = [string]$err.Exception.ToString() } catch {}
  if ($DeadHrs -contains $hr) { return $true }
  if ($all -match '0x800706BE|0x800706BF|0x80010108|0x800706BA|remote procedure call failed|RPC server is unavailable|object invoked has disconnected') { return $true }
  return (-not (Test-ExcelAlive))
}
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
$script:ExcelDead = $false
function Invoke-ComRetry([scriptblock]$Action, [string]$Label, [int]$MaxTries = 60) {
  for ($t = 1; $t -le $MaxTries; $t++) {
    try { $r = & $Action; return $r } catch {
      $hr = 0; try { $hr = [int]$_.Exception.HResult } catch {}
      if (Test-ExcelDead $_) {
        $script:ExcelDead = $true
        Log ("EXCEL_DEAD on {0} hr=0x{1:X8} alive={2} msg={3}" -f $Label, $hr, (Test-ExcelAlive), $_.Exception.Message)
        throw
      }
      if (-not (Test-ExcelBusy $_) -or $t -eq $MaxTries) { Log "COM FAIL on $Label try=$t/$MaxTries hr=$hr msg=$($_.Exception.Message)"; throw }
      Log "BUSY retry $t/$MaxTries on $Label (hr=$hr)" | Out-Host
      Start-Sleep -Milliseconds (300 * [Math]::Min($t, 10))
    }
  }
}
function Get-TargetWorkbook($excel) {
  $wantPath = $env:WORKBOOK_PATH
  $wantName = if ($wantPath) { Split-Path -Leaf $wantPath } else { "Test PC2 COl Cron and Dialer for BOT.xlsx" }
  foreach ($w in @($excel.Workbooks)) { if ([string]$w.Name -eq $wantName) { return $w } }
  return $null
}
function Wait-CalcReady($excel, [string]$label) {
  $t0 = Get-Date; $deadline = $t0.AddSeconds($readyTimeout); $i = 0
  while ($true) {
    $state = [int](Invoke-ComRetry { [int]$excel.CalculationState } "CalcState" 200)
    $ready = [bool](Invoke-ComRetry { [bool]$excel.Ready } "Ready" 200)
    if ($state -eq 0 -and $ready) { Log "READY ($label) CalculationState=0 Ready=True waited=$([int]((Get-Date)-$t0).TotalSeconds)s"; return $true }
    if ((Get-Date) -gt $deadline) { Log "WARN READY timeout ($label) after ${readyTimeout}s: CalculationState=$state Ready=$ready - continuing"; return $false }
    if ($i % 15 -eq 0) { Log "waiting for calc/Ready ($label): CalculationState=$state Ready=$ready" }
    $i++; Start-Sleep -Seconds 1
  }
}

try {
  $script:Summary.phase = "attach"
  . (Join-Path $PSScriptRoot "pc2_excel_gate.ps1")
  Wait-PC2ExcelReady -Label "final save start" -LogPath $logPath
  if (-not $script:PC2Gate.Ok) { Log "FAIL target workbook not open (Excel not ready after the READY gate timeout)"; Finish 2 "Excel/Test PC2 not ready: $($script:PC2Gate.Reason)" }
  $excel = $script:PC2Gate.Excel
  try { $xp = [uint32]0; [void][PC2Bot.Win]::GetWindowThreadProcessId([IntPtr]([int64]$excel.Hwnd), [ref]$xp); $script:XlPid = [int]$xp } catch { $script:XlPid = 0 }
  $script:Summary.excel_pid = $script:XlPid
  Log "Attached to running Excel pid=$($script:XlPid)"
  foreach ($w in @($excel.Workbooks)) { Log ("Open WB: " + $w.Name + " Saved=" + $w.Saved) }
  $wb = Get-TargetWorkbook $excel
  if (-not $wb) { Log "FAIL target workbook not open"; Finish 2 "target workbook not open" }
  $script:Summary.workbook = [string]$wb.Name

  $script:Summary.phase = "ready"
  try { $script:AlertsWere = [bool]$excel.DisplayAlerts; $script:AlertsXl = $excel } catch {}   # restored in Finish
  Invoke-ComRetry { $excel.DisplayAlerts = $false; $null } "Alerts"
  try { Invoke-ComRetry { $wb.AutoSaveOn = $false; $null } "AutoSaveOff"; Log ("AutoSaveOn=" + $wb.AutoSaveOn) } catch { if ($script:ExcelDead) { throw }; Log "AutoSaveOff skip $_" }
  [void](Wait-CalcReady $excel "before settle")
  try { Invoke-ComRetry { $excel.EnableEvents = $true; $null } "EventsOn" } catch { if ($script:ExcelDead) { throw } }
  try { Invoke-ComRetry { $excel.ScreenUpdating = $true; $null } "SUOn" } catch { if ($script:ExcelDead) { throw } }
  Log "ScreenUpdating=$($excel.ScreenUpdating) EnableEvents=$($excel.EnableEvents) Calculation=$($excel.Calculation)"

  $script:Summary.phase = "settle"
  if ($settleSeconds -gt 0) {
    Log "SETTLE ${settleSeconds}s before safety copy + Save (run.pre_save_settle_seconds)"
    $end = (Get-Date).AddSeconds($settleSeconds)
    while ((Get-Date) -lt $end) {
      if (-not (Test-ExcelAlive)) { $script:ExcelDead = $true; throw "Excel process $($script:XlPid) exited during settle" }
      Start-Sleep -Seconds ([Math]::Min(5, [Math]::Max(1, [int](($end - (Get-Date)).TotalSeconds))))
    }
    [void](Wait-CalcReady $excel "after settle")
  }

  # ---- SAFETY COPY (local, non-OneDrive). The open workbook's name/path/Saved state are not changed by SaveCopyAs.
  $script:Summary.phase = "safety_copy"
  $copyPath = $null
  New-Item -ItemType Directory -Force -Path $safetyDir | Out-Null
  $base = [IO.Path]::GetFileNameWithoutExtension([string]$wb.Name)
  $ext = [IO.Path]::GetExtension([string]$wb.Name); if (-not $ext) { $ext = ".xlsx" }
  $target = Join-Path $safetyDir ("{0}_{1}{2}" -f $base, (Get-Date -Format "yyyyMMdd_HHmmss"), $ext)
  $tc = Get-Date
  Log "SAFETY_COPY_START -> $target"
  try {
    Invoke-ComRetry { $wb.SaveCopyAs($target); $null } "SaveCopyAs" 60
    if (Test-Path -LiteralPath $target) {
      $bytes = (Get-Item -LiteralPath $target).Length
      if ($bytes -gt 0) {
        $copyPath = $target
        $script:Summary.safety_copy = $copyPath; $script:Summary.safety_copy_bytes = $bytes
        Log ("SAFETY_COPY_OK path={0} size={1:N1} MB ({2} bytes) seconds={3}" -f $copyPath, ($bytes / 1MB), $bytes, [int]((Get-Date) - $tc).TotalSeconds)
      } else { Log "WARN SAFETY_COPY empty file $target - continuing to the real Save" }
    } else { Log "WARN SAFETY_COPY file not found after SaveCopyAs: $target - continuing to the real Save" }
  } catch {
    if ($script:ExcelDead -or (Test-ExcelDead $_)) { throw }
    Log "WARN SAFETY_COPY_FAILED (Excel still alive) hr=$($_.Exception.HResult) msg=$($_.Exception.Message) - continuing to the real Save"
  }
  Write-Summary
  if ($copyPath) {
    # keep only the newest N bot safety copies of THIS workbook (our own files only)
    try {
      $old = @(Get-ChildItem -LiteralPath $safetyDir -File | Where-Object { $_.Name -like "${base}_*$ext" } | Sort-Object LastWriteTime -Descending | Select-Object -Skip $keepCopies)
      foreach ($o in $old) { Remove-Item -LiteralPath $o.FullName -Force; Log "SAFETY_COPY_PRUNED $($o.Name)" }
    } catch { Log "WARN safety copy prune: $($_.Exception.Message)" }
  }

  # ---- ONE real Save
  $script:Summary.phase = "save"
  $t0 = Get-Date
  Log "SAVE_START $($wb.Name) Calculation=$($excel.Calculation)"
  $saveDeadline = (Get-Date).AddSeconds($saveRetryWindow); $attempt = 0; $saved = $false
  while ($true) {
    $attempt++
    $script:Summary.phase = "save"
    $saveErr = $null
    try { Invoke-ComRetry { $wb.Save(); $null } "Save" 120 } catch {
      if ($script:ExcelDead -or (Test-ExcelDead $_)) { throw }
      $saveErr = $_
    }
    $script:Summary.phase = "verify"
    if (-not $saveErr) { $saved = [bool](Invoke-ComRetry { $wb.Saved } "SavedFlag" 200) }
    if ($saved) { break }
    $why = if ($saveErr) { "hr=0x{0:X8} {1}" -f ([int]$saveErr.Exception.HResult), ([string]$saveErr.Exception.Message).Split("`n")[0] } else { "Save returned but Saved=False" }
    $script:Summary.save_attempts = $attempt; $script:Summary.last_save_error = $why
    if ((Get-Date).AddSeconds($saveRetryInterval) -gt $saveDeadline) {
      Log "FINAL_SAVE FAILED after $attempt attempt(s) over ${saveRetryWindow}s (lock/conflict/upload, Excel alive): $why"
      if ($script:Summary.safety_copy) { Log "Refreshed copy is safe at $($script:Summary.safety_copy)" }
      Finish 1 "Save failed (not a crash) after $attempt attempt(s): $why"
    }
    Log "WARN SAVE_RETRY attempt $attempt failed (Excel alive - lock/conflict/upload?): $why - waiting ${saveRetryInterval}s"
    Write-Summary
    Start-Sleep -Seconds $saveRetryInterval
    # re-gate (re-attach, wait Ready) and re-find the same workbook by exact name before retrying
    Wait-PC2ExcelReady -Label "before save retry $($attempt + 1)" -LogPath $logPath
    if (-not $script:PC2Gate.Ok) { if (-not (Test-ExcelAlive)) { $script:ExcelDead = $true; throw "Excel exited while waiting to retry Save" }; continue }
    $excel = $script:PC2Gate.Excel; $wb = $script:PC2Gate.Workbook
  }
  $script:Summary.save_attempts = $attempt
  $script:Summary.saved = $saved; $script:Summary.save_seconds = [int]((Get-Date) - $t0).TotalSeconds
  Log "SAVE_END Saved=$saved seconds=$($script:Summary.save_seconds)"
  if (-not $saved) { Log "FINAL_SAVE FAILED (Saved=False)"; Finish 1 "Saved=False after Save" }

  # 2026-11-11: the 12:35 Save reported Saved=True but the open/disk workbook had dropped BOB BD/BE
  # and PC2 1 + Dialer!A2 lost * BE="Keep" (the local safety copy still had them). Fail the run if that happens.
  # 2026-11-20: the Keep filter is now BB="Keep" (Ops Lead; Owner OK t3547s10926).
  $script:Summary.phase = "post_save_keep_check"
  $pc2s = $null; $bobs = $null
  foreach ($ws in @($wb.Worksheets)) {
    if ($ws.Name -eq 'PC2 1 + Dialer') { $pc2s = $ws }
    if ($ws.Name -match '(?i)^BOB(\b|\s*-|$)') { $bobs = $ws }
  }
  if (-not $pc2s) { Log "FINAL_SAVE FAILED: 'PC2 1 + Dialer' missing after Save"; Finish 1 "PC2 1 + Dialer missing after Save" }
  if (-not $bobs) { Log "FINAL_SAVE FAILED: BOB sheet missing after Save"; Finish 1 "BOB sheet missing after Save" }
  $a2now = [string](Invoke-ComRetry { [string]$pc2s.Range('A2').Formula } "PostSaveA2" 80)
  $be1 = [string](Invoke-ComRetry { [string]$bobs.Range('BE1').Text } "PostSaveBE1" 80)
  $be2 = [string](Invoke-ComRetry { [string]$bobs.Range('BE2').Formula } "PostSaveBE2" 80)
  $bd1 = [string](Invoke-ComRetry { [string]$bobs.Range('BD1').Text } "PostSaveBD1" 80)
  $bd2 = [string](Invoke-ComRetry { [string]$bobs.Range('BD2').Formula } "PostSaveBD2" 80)
  $script:Summary.post_save_a2 = $a2now
  $script:Summary.post_save_be_header = $be1
  # 2026-11-20 (Owner OK t3547s10926, Ops Lead): the approved dialer filter is BB="Keep" (BB = BE and BG Keep); the old BE="Keep" filter is not expected.
  $keepOk = ($a2now -match '!BB:BB="Keep"' -and $a2now -notmatch '!BE:BE="Keep"' -and $a2now -match 'BA:BA="1\+ pay DPD"' -and $a2now -match 'BA:BC')
  $bb2 = [string](Invoke-ComRetry { [string]$bobs.Range('BB2').Formula } "PostSaveBB2" 80)
  $bbOk = ($bb2 -match '^=')
  $script:Summary.post_save_bb2 = $bb2
  # 0 Pay PC2 A2 + BOB BF2/BG2: warnings only (logged, never fail the run)
  $zs = $null; foreach ($ws in @($wb.Worksheets)) { if ($ws.Name -eq '0 Pay PC2') { $zs = $ws; break } }
  if ($zs) {
    $z2 = [string](Invoke-ComRetry { [string]$zs.Range('A2').Formula } "PostSaveZeroA2" 80)
    $script:Summary.post_save_zero_a2 = $z2
    if ($z2 -notmatch '!BB:BB="Keep"' -or $z2 -match '!BE:BE="Keep"') { Log "POST_SAVE_WARN 0 Pay PC2!A2 is not the BB=""Keep"" filter: $z2" }
  } else { Log "POST_SAVE_WARN sheet '0 Pay PC2' not found" }
  foreach ($cc in @('BF2', 'BG2')) {
    $fx = [string](Invoke-ComRetry { [string]$bobs.Range($cc).Formula } "PostSave$cc" 80)
    if ($fx -notmatch '^=') { Log "POST_SAVE_WARN BOB $cc is not a formula (BB Keep depends on BF/BG)" }
  }
  $beOk = ($be1 -eq 'Cancel Reason Check' -and $be2 -match '^=')
  $bdOk = ($bd1 -eq 'Cancel Lookup' -and $bd2 -match '^=')
  if (-not $keepOk -or -not $bdOk -or -not $beOk -or -not $bbOk) {
    $why = "after Save, PC2 1 + Dialer!A2 BB=Keep filter or BOB BB/BD/BE is missing (A2=$a2now; BB2=$bb2; BE1=$be1; BD1=$bd1)"
    Log "FINAL_SAVE FAILED post-save Keep/BE check: $why"
    if ($script:Summary.safety_copy) { Log "Refreshed copy (with Keep/BE if they were present before Save) is at $($script:Summary.safety_copy)" }
    Finish 1 $why
  }
  Log "POST_SAVE_KEEP_OK A2 has BB=Keep; BOB BB2 formula; BE='Cancel Reason Check' BD='Cancel Lookup'"
  Log "FINAL_SAVE_OK"
  Finish 0 "saved"
} catch {
  $err = $_
  $dead = $script:ExcelDead -or (Test-ExcelDead $err)
  $hr = 0; try { $hr = [int]$err.Exception.HResult } catch {}
  $phase = $script:Summary.phase
  if ($dead) {
    $script:Summary.crashed = $true
    if ($phase -eq "save" -or $phase -eq "verify") {
      $where = if ($script:Summary.safety_copy) { "refreshed copy at $($script:Summary.safety_copy)" } else { "NO safety copy was written" }
      Log ("FATAL EXCEL CRASHED DURING SAVE - {0} (hr=0x{1:X8}, Excel pid {2} alive={3})" -f $where, $hr, $script:XlPid, (Test-ExcelAlive))
      Finish 70 "EXCEL CRASHED DURING SAVE - $where"
    }
    if ($phase -eq "safety_copy") {
      Log ("FATAL EXCEL CRASHED DURING SAFETY COPY - no refreshed copy written; OneDrive workbook unchanged (hr=0x{0:X8}, Excel pid {1})" -f $hr, $script:XlPid)
      Finish 71 "EXCEL CRASHED DURING SAFETY COPY - no refreshed copy written"
    }
    Log ("FATAL EXCEL CRASHED/DISCONNECTED during {0} (before safety copy) hr=0x{1:X8}" -f $phase, $hr)
    Finish 72 "EXCEL CRASHED during $phase (before safety copy)"
  }
  Log "FINAL_SAVE FAILED during $phase hr=$hr msg=$($err.Exception.Message)"
  Finish 1 "error during ${phase}: $($err.Exception.Message)"
}
