# Preflight (read-only): Excel running, Test PC2 open, not read-only, nobody else editing it.
# Opens Test PC2 (visible) if Excel/the workbook is not open; never writes or saves the workbook and never Quits Excel.
# One exception (2026-12-05): a same-name Test PC2 from the WRONG folder is closed (never saved) and swapped for the
# shared copy - see Switch-PC2WrongCopy.
#  - waits (READY gate) up to PC2_READY_TIMEOUT_SECONDS for Excel + Test PC2 + Ready
#  - "in use" = workbook ReadOnly, or Workbook.UserStatus lists someone other than Application.UserName,
#    or MultiUserEditing with other users. Rechecks every INUSE_RECHECK_SECONDS up to INUSE_MAX_WAIT_SECONDS.
# Exit: 0 ok | 2 Excel/Test PC2 not ready | 4 workbook in use by others (skip the run)
$ErrorActionPreference = "Stop"
$logPath = "C:\Users\<user>\Downloads\preflight_log.txt"
$summaryPath = if ($env:PREFLIGHT_SUMMARY) { $env:PREFLIGHT_SUMMARY } else { "C:\Users\<user>\Downloads\preflight_summary.json" }
function Log($m) { $line = "$(Get-Date -Format o) $m"; Add-Content -Path $logPath -Value $line; Write-Output $line }
"" | Set-Content -Path $logPath -Encoding UTF8
. (Join-Path $PSScriptRoot "pc2_excel_gate.ps1")
$recheck = [Math]::Max(10, (Get-PC2IntEnv "INUSE_RECHECK_SECONDS" 120))
$maxWait = Get-PC2IntEnv "INUSE_MAX_WAIT_SECONDS" 1200
$label = if ($env:PC2_GATE_LABEL) { $env:PC2_GATE_LABEL } else { "preflight" }
$sum = [ordered]@{ ok = $false; label = $label; excel_pid = $null; workbook = $null; read_only = $null; multi_user = $null
                   me = $null; users = @(); others = @(); waited_seconds = 0; message = "" }
function Save-Sum { try { ($sum | ConvertTo-Json -Depth 4) | Set-Content -Path $summaryPath -Encoding UTF8 } catch {} }

# (2026-10-13) Auto-open: if Excel is not running, or Test PC2 is not open, open it here (visible, via COM) instead of
# waiting out the gate with "Workbooks collection empty". Never closes or saves anything; the workbook stays open.
function Open-PC2IfMissing {
  $path = if ($env:WORKBOOK_PATH) { $env:WORKBOOK_PATH } else { "C:\PC2 Workbook\Test PC2 COl Cron and Dialer for BOT.xlsx" }
  $name = Split-Path -Leaf $path
  $xl = $null
  try { $xl = [Runtime.InteropServices.Marshal]::GetActiveObject("Excel.Application") } catch { $xl = $null }
  if ($null -eq $xl) {
    Log "AUTO-OPEN: Excel not running - starting Excel (visible)"
    $xl = New-Object -ComObject Excel.Application
  }
  try { $xl.Visible = $true; $xl.UserControl = $true } catch {}
  $found = $false
  for ($k = 1; $k -le 20 -and -not $found; $k++) {
    try { foreach ($w in @($xl.Workbooks)) { if ([string]$w.Name -eq $name) { $found = $true; break } }; break }
    catch { Start-Sleep -Seconds 3 }
  }
  if ($found) { return }
  if (-not (Test-Path -LiteralPath $path)) { Log "AUTO-OPEN: workbook file not found: $path"; return }
  Log "AUTO-OPEN: '$name' not open - opening $path (visible)"
  for ($k = 1; $k -le 20; $k++) {
    try { [void]$xl.Workbooks.Open($path, 0, $false); try { $xl.Visible = $true; $xl.UserControl = $true } catch {}; Log "AUTO-OPEN: opened '$name'"; return }
    catch { Log "AUTO-OPEN: Open try $k failed: $($_.Exception.Message.Split("`n")[0])"; Start-Sleep -Seconds 5 }
  }
}
try { Open-PC2IfMissing } catch { Log "AUTO-OPEN error: $($_.Exception.Message)" }

# (2026-12-05, Owner: "closes the wrong copy if it's open and opens the right copy ... to not hold up the chain")
# Excel holds only ONE workbook per name, so a same-name Test PC2 from another folder (12/04 + 12/05: Owner's OneDrive
# Desktop copy in Ops Lead's Excel) blocks the shared copy and stopped the 12/05 chain. Swap it once per run:
#  - the shared copy must be reachable first, else nothing is touched;
#  - nothing is ever saved INTO the wrong copy: unsaved changes are kept as a SaveCopyAs safety copy in
#    "<Downloads>\Test PC2 wrong-copy saves", then the wrong copy is closed without saving and the shared copy opened.
# Call at script level (its Log lines reach stdout); the result is in $script:PC2Swap (.Ok, .Reason, .Kept).
function Switch-PC2WrongCopy($Xl, $Wb, [string]$Want) {
  $script:PC2Swap = @{ Ok = $false; Reason = ""; Kept = "" }
  $have = ""; try { $have = [string]$Wb.FullName } catch {}
  if (-not (Test-Path -LiteralPath $Want)) { $script:PC2Swap.Reason = "the shared copy $Want is not reachable from this PC - left '$have' open"; return }
  $dirty = $true; try { $dirty = -not [bool]$Wb.Saved } catch {}
  if ($dirty) {
    try {
      $dir = Join-Path $PSScriptRoot "Test PC2 wrong-copy saves"
      New-Item -ItemType Directory -Force -Path $dir | Out-Null
      $copy = Join-Path $dir ("{0} {1}" -f (Get-Date -Format "yyyyMMdd_HHmmss"), [string]$Wb.Name)
      $Wb.SaveCopyAs($copy)
      $script:PC2Swap.Kept = $copy
      Log "WRONG COPY had unsaved changes - kept them in '$copy' (the wrong copy itself was not saved)"
    } catch {
      $script:PC2Swap.Reason = "the wrong copy '$have' has unsaved changes and the safety copy failed ($($_.Exception.Message.Split("`n")[0])) - left it open"
      return
    }
  }
  try { $Wb.Close($false) } catch { $script:PC2Swap.Reason = "could not close the wrong copy '$have': $($_.Exception.Message.Split("`n")[0])"; return }
  Log "WRONG COPY closed (not saved): '$have'"
  for ($k = 1; $k -le 20; $k++) {
    try {
      [void]$Xl.Workbooks.Open($Want, 0, $false); try { $Xl.Visible = $true; $Xl.UserControl = $true } catch {}
      Log "WRONG COPY swap: opened the shared copy '$Want'"; $script:PC2Swap.Ok = $true; return
    } catch { Log "WRONG COPY swap: open try $k failed: $($_.Exception.Message.Split("`n")[0])"; Start-Sleep -Seconds 5 }
  }
  $script:PC2Swap.Reason = "closed the wrong copy '$have' but could not open '$Want'"
}
$swapTried = $false
$t0 = Get-Date
while ($true) {
  Wait-PC2ExcelReady -Label $label -LogPath $logPath
  if (-not $script:PC2Gate.Ok) { $sum.message = "Excel/Test PC2 not ready: $($script:PC2Gate.Reason)"; Save-Sum; Log "PREFLIGHT FAIL $($sum.message)"; exit 2 }
  $excel = $script:PC2Gate.Excel; $wb = $script:PC2Gate.Workbook
  $me = ""; try { $me = [string]$excel.UserName } catch {}
  $ro = $null; try { $ro = [bool]$wb.ReadOnly } catch {}
  $mu = $null; try { $mu = [bool]$wb.MultiUserEditing } catch {}
  $users = @()
  try {
    $us = $wb.UserStatus
    if ($null -ne $us) {
      for ($i = $us.GetLowerBound(0); $i -le $us.GetUpperBound(0); $i++) {
        $users += [ordered]@{ name = [string]$us[$i, 1]; since = [string]$us[$i, 2]; mode = [string]$us[$i, 3] }
      }
    }
  } catch { Log "UserStatus not readable: $($_.Exception.Message)" }
  # 2026-12-04 (Owner: "it should just be using the shared copy version"): Excel finds Test PC2 by NAME, so a different copy
  # with the same name (12/04: Owner's OneDrive Desktop copy in Ops Lead's Excel) was refreshed and saved instead of the shared file.
  $want = if ($env:WORKBOOK_PATH) { $env:WORKBOOK_PATH } else { "" }
  $have = ""; try { $have = [string]$wb.FullName } catch {}
  if ($want -and ($have.Trim().Replace("/", "\").TrimEnd("\") -ine $want.Trim().Replace("/", "\").TrimEnd("\"))) {
    $why = ""
    if (-not $swapTried) {
      $swapTried = $true
      Log "PREFLIGHT WRONG COPY open='$have' wanted='$want' - closing it and opening the shared copy"
      Switch-PC2WrongCopy -Xl $excel -Wb $wb -Want $want
      if ($script:PC2Swap.Ok) { $sum.swapped_from = $have; $sum.kept_unsaved_copy = $script:PC2Swap.Kept; continue }
      $why = " (auto-swap did not run: $($script:PC2Swap.Reason))"
    }
    $sum.workbook = $have
    $sum.message = "the Test PC2 open in this Excel is a different copy ($have) - this bot only uses $want$why. Close that copy in Excel, then run again; nothing was pasted"
    Save-Sum; Log "PREFLIGHT FAIL WRONG COPY open='$have' wanted='$want'"; exit 2
  }
  $others = @($users | Where-Object { $_.name -and ($_.name.Trim() -ne $me.Trim()) } | ForEach-Object { $_.name })
  $sum.workbook = [string]$wb.FullName; $sum.read_only = $ro; $sum.multi_user = $mu; $sum.me = $me
  $sum.users = $users; $sum.others = $others; $sum.waited_seconds = [int]((Get-Date) - $t0).TotalSeconds
  Log ("PREFLIGHT check: ReadOnly={0} MultiUserEditing={1} me='{2}' UserStatus=[{3}] others=[{4}]" -f $ro, $mu, $me, (($users | ForEach-Object { "$($_.name) (mode $($_.mode))" }) -join '; '), ($others -join ', '))
  $inUse = ($ro -eq $true) -or ($others.Count -gt 0)
  if (-not $inUse) { $sum.ok = $true; $sum.message = "ok"; Save-Sum; Log "PREFLIGHT OK after $($sum.waited_seconds)s"; exit 0 }
  $who = if ($others.Count -gt 0) { $others -join ', ' } else { "unknown user (workbook opened read-only)" }
  if (((Get-Date) - $t0).TotalSeconds + $recheck -gt $maxWait) {
    $sum.message = "workbook in use by $who"; Save-Sum
    Log "PREFLIGHT FAIL workbook in use by $who (waited $($sum.waited_seconds)s of ${maxWait}s) - skipping the run, nothing pasted"
    exit 4
  }
  Log "PREFLIGHT WAIT workbook in use by $who - rechecking in ${recheck}s (up to ${maxWait}s total)"
  Save-Sum
  Start-Sleep -Seconds $recheck
}
