# Hello World Keepalive - nudges the Grok Bot desktop app by sending "hello, world" to the Hello World bot.
# v2: verifies delivery (prompt box cleared + a NEW "You: hello, world" entry in the transcript) and retries up to 3 times.
$ErrorActionPreference = 'Stop'
$Dir = Split-Path -Parent $MyInvocation.MyCommand.Path
$Log = Join-Path $Dir 'keepalive.log'
$Exe = "$env:LOCALAPPDATA\Programs\Grok Bot\Grok Bot.exe"
$Link = 'grokbot://app/v1/agent?id=<AGENT_ID>'
$Msg = 'hello, world'
$MaxAttempts = 3
$OtherBots = '^(Chief Officer|Grok Bot|Clarky|Sauron|Obie|Tasky|Audy|Botsy|Watch Tower) '
function L($s) { Add-Content -LiteralPath $Log -Value ("{0}  {1}" -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $s) }
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes, System.Windows.Forms
Add-Type -TypeDefinition 'using System; using System.Runtime.InteropServices;
public class KA { [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
[DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr h);
[DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr h, int n);
[DllImport("user32.dll")] public static extern bool IsIconic(IntPtr h);
[DllImport("user32.dll")] public static extern void keybd_event(byte k, byte s, uint f, UIntPtr e); }'
$UA = [System.Windows.Automation.AutomationElement]; $CT = [System.Windows.Automation.ControlType]
function Find-All($root, $type) { $root.FindAll([System.Windows.Automation.TreeScope]::Descendants, (New-Object System.Windows.Automation.PropertyCondition ($UA::ControlTypeProperty), $type)) }
function Get-Win { Get-Process 'Grok Bot' -EA SilentlyContinue | ? { $_.MainWindowHandle -ne 0 -and $_.MainWindowTitle } | select -First 1 }
function Get-Prompt($root) { Find-All $root $CT::Edit | ? { $_.Current.Name -eq 'Prompt' } | select -First 1 }
function Get-PromptText($edit) { try { [string]($edit.GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern)).Current.Value } catch { '' } }
function Get-OtherBot($root) { Find-All $root $CT::Group | ? { $_.Current.Name -match $OtherBots } | select -First 1 }
function Focus-Win($h) {
  if ([KA]::IsIconic($h)) { [KA]::ShowWindow($h, 9) | Out-Null; Start-Sleep -Milliseconds 500 }
  [KA]::keybd_event(0x12,0,0,[UIntPtr]::Zero); [KA]::keybd_event(0x12,0,2,[UIntPtr]::Zero)  # ALT tap lets SetForegroundWindow work
  [KA]::SetForegroundWindow($h) | Out-Null; Start-Sleep 1
}
# transcript state: ids of user entries (t<N>u...-timestamp) and number of "You hello, world" entries
function Get-State($root) {
  $ids = @(Find-All $root $CT::Text | ? { $_.Current.AutomationId -match '^sand-conversation-entry-t\d+u.*-timestamp$' } | % { $_.Current.AutomationId })
  $n = @(Find-All $root $CT::Group | ? { $_.Current.Name -eq "You $Msg" }).Count
  [pscustomobject]@{ Ids = $ids; Count = $n }
}
# v3: a modal "Update ready" dialog ("Restart to update") hides the whole UI (no Prompt box) until the app restarts - handle it.
function Handle-UpdateDialog($root) {
  $btn = Find-All $root $CT::Button | ? { $_.Current.Name -eq 'Restart to update' } | select -First 1
  if (-not $btn) { return $false }
  L "NOTE: 'Update ready' dialog is blocking the Grok Bot UI - clicking 'Restart to update' and waiting for the app to come back"
  $old = @(Get-Process 'Grok Bot' -EA SilentlyContinue | % { $_.Id })
  try { ($btn.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern)).Invoke() } catch { }
  for ($i=0; $i -lt 45; $i++) { Start-Sleep 2; if (-not (Get-Process 'Grok Bot' -EA SilentlyContinue | ? { $old -contains $_.Id })) { break } }
  Start-Sleep 5
  if (-not (Get-Win) -and -not (Get-Process 'Grok Bot' -EA SilentlyContinue)) { L 'App did not relaunch after update - starting it'; Start-Process $Exe }
  for ($i=0; $i -lt 45 -and -not (Get-Win); $i++) { Start-Sleep 2 }
  Start-Sleep 15
  return $true
}
# put a saved user draft back into the prompt box (SendKeys special characters escaped)
function Restore-Draft($root) {
  if (-not $script:Draft) { return }
  try {
    $t = ($script:Draft -replace '([+^%~(){}\[\]])', '{$1}') -replace "`r?`n", '+{ENTER}'
    $e = Get-Prompt $root; if ($e) { $e.SetFocus(); Start-Sleep -Milliseconds 300 }
    [System.Windows.Forms.SendKeys]::SendWait($t); Start-Sleep -Milliseconds 500
    L "Restored the saved draft to the prompt box (now '$((Get-PromptText (Get-Prompt $root)).Trim())')"
  } catch { L "WARN could not restore draft (it is saved in keepalive_drafts.log): $($_.Exception.Message)" }
  $script:Draft = $null
}
function Send-Once($w) {
  $h = $w.MainWindowHandle
  Start-Process $Link; Start-Sleep 4
  Focus-Win $h
  $root = $UA::FromHandle($h)
  if (Handle-UpdateDialog $root) { throw 'Update dialog was blocking the UI; app restarted - retrying' }
  # wake Chromium accessibility, then locate the composer
  $edit = $null; for ($i=0; $i -lt 10 -and -not $edit; $i++) { $edit = Get-Prompt $root; if (-not $edit) { Start-Sleep 1 } }
  if (-not $edit) { if (Handle-UpdateDialog $root) { throw 'Update dialog was blocking the UI; app restarted - retrying' }; throw 'Prompt box not found' }
  # safety: make sure we are in the Hello World chat, not another bot's chat
  $other = Get-OtherBot $root
  if ($other) {
    $hw = Find-All $root $CT::Button | ? { $_.Current.Name -like 'Hello World*' } | select -First 1
    if ($hw) { ($hw.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern)).Invoke(); Start-Sleep 3
      $other = Get-OtherBot $root; $edit = Get-Prompt $root }
  }
  if ($other) { throw 'Not in the Hello World chat (another bot''s messages visible) - aborted without typing' }
  $head = Find-All $root $CT::Text | ? { $_.Current.AutomationId -eq 'sand-conversation-heading' } | select -First 1
  if ($head -and $head.Current.Name -ne 'Hello World') { throw "Not in the Hello World chat (heading is '$($head.Current.Name)') - aborted without typing" }
  # make sure keystrokes will really go to the Grok Bot window
  if ([KA]::GetForegroundWindow() -ne $h) { Focus-Win $h }
  if ([KA]::GetForegroundWindow() -ne $h) { throw 'Grok Bot window is not in the foreground (PC locked or another app has focus) - aborted without typing' }
  # composer must be empty, or only hold a leftover copy of our own message from a failed attempt
  # v4: never stall on leftover text. Our own partial/leftover message is just cleared; anyone else's draft is
  # saved to keepalive_drafts.log, cleared, and put back in the box after the send so nothing is lost.
  $raw = Get-PromptText $edit; $cur = $raw.Trim()
  $clear = $false
  if ($cur -ne '') {
    $clear = $true
    if (-not ($cur -match '^(hello, world\s*)+$' -or $Msg.StartsWith($cur))) {
      if ($script:Draft) { L "NOTE: prompt box still held text ('$cur') on retry - clearing; original draft already saved" } else {
      $script:Draft = $raw
      Add-Content -LiteralPath (Join-Path $Dir 'keepalive_drafts.log') -Value ("{0}  {1}" -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $raw)
      L "NOTE: prompt box held a draft ('$cur') - saved to keepalive_drafts.log, clearing it to send, will restore it after" }
    }
  }
  $before = Get-State $root
  $edit.SetFocus(); Start-Sleep -Milliseconds 400
  if ($clear) { [System.Windows.Forms.SendKeys]::SendWait('^a{DELETE}'); Start-Sleep -Milliseconds 300 }
  [System.Windows.Forms.SendKeys]::SendWait($Msg); Start-Sleep -Milliseconds 600
  $typed = (Get-PromptText (Get-Prompt $root)).Trim()
  if ($typed -ne $Msg) { throw "Typed text did not appear in the prompt box (prompt shows '$typed')" }
  if ([KA]::GetForegroundWindow() -ne $h) { throw 'Focus left Grok Bot before Enter - Enter not pressed' }
  [System.Windows.Forms.SendKeys]::SendWait('{ENTER}')
  # verify: prompt empty again AND a new user entry "hello, world" in the transcript
  $why = ''
  for ($i=0; $i -lt 20; $i++) {
    Start-Sleep 1
    $e2 = Get-Prompt $root; $p = if ($e2) { (Get-PromptText $e2).Trim() } else { '?' }
    $s = Get-State $root
    $new = @($s.Ids | ? { $before.Ids -notcontains $_ })
    $why = "prompt='$p', new user entries=$($new.Count), 'You hello, world' entries $($before.Count)->$($s.Count)"
    if ($p -eq '' -and $new.Count -ge 1 -and $s.Count -ge 1) { Restore-Draft $root; return $why }
  }
  throw "Delivery NOT verified ($why)"
}
$prev = [KA]::GetForegroundWindow(); $wasMin = $false; $h = [IntPtr]::Zero
try {
  if (Get-Process LogonUI -EA SilentlyContinue) { L 'NOTE: PC appears locked; trying anyway (typing may not reach the app).' }
  $ok = $false; $reason = ''; $script:Draft = $null
  for ($a=1; $a -le $MaxAttempts -and -not $ok; $a++) {
    try {
      $w = Get-Win
      if (-not $w) {
        L 'Grok Bot window not found - launching'
        if (-not (Get-Process 'Grok Bot' -EA SilentlyContinue)) { Start-Process $Exe } else { Start-Process $Link }
        for ($i=0; $i -lt 30 -and -not ($w = Get-Win); $i++) { Start-Sleep 2 }
        if ($w) { Start-Sleep 5 }
      }
      if (-not $w) { throw 'Grok Bot window not found after launch' }
      $h = $w.MainWindowHandle; if ($a -eq 1) { $wasMin = [KA]::IsIconic($h) }
      $detail = Send-Once $w
      $ok = $true
      L "OK verified: sent '$Msg' to Hello World (attempt $a/$MaxAttempts, pid $($w.Id); $detail)"
    } catch {
      $reason = $_.Exception.Message
      if ($a -lt $MaxAttempts) { L "RETRY attempt $a/$MaxAttempts failed: $reason"; Start-Sleep (5 * $a * $a) }
    }
  }
  if (-not $ok) { L "FAIL after $MaxAttempts attempts: $reason"; if ($script:Draft) { $w = Get-Win; if ($w) { Restore-Draft ($UA::FromHandle($w.MainWindowHandle)) } } }
} catch { L "FAIL $($_.Exception.Message)" }
finally {
  Start-Sleep 1
  if ($prev -ne [IntPtr]::Zero) { [KA]::keybd_event(0x12,0,0,[UIntPtr]::Zero); [KA]::keybd_event(0x12,0,2,[UIntPtr]::Zero); [KA]::SetForegroundWindow($prev) | Out-Null }
  if ($wasMin -and $h -ne [IntPtr]::Zero) { [KA]::ShowWindow($h, 6) | Out-Null }
}
