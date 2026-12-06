param([string]$Action, [string]$ArgFile)
$ErrorActionPreference = 'Stop'
function Split-Full($full) { $i = $full.LastIndexOf('\'); @{ Path = $full.Substring(0, $i + 1); Name = $full.Substring($i + 1) } }
function Describe-Trigger($t) {
  $cls = $t.CimClass.CimClassName; $s = ''
  $at = ''; if ($t.StartBoundary) { try { $at = ([datetime]$t.StartBoundary).ToString('h:mm tt') } catch {} }
  switch ($cls) {
    'MSFT_TaskDailyTrigger'  { $s = "Daily at $at" }
    'MSFT_TaskWeeklyTrigger' {
      $names = @(); $d = [int]$t.DaysOfWeek; $map = 'Sun','Mon','Tue','Wed','Thu','Fri','Sat'
      for ($k = 0; $k -lt 7; $k++) { if ($d -band (1 -shl $k)) { $names += $map[$k] } }
      $s = ($names -join ',') + " at $at" }
    'MSFT_TaskTimeTrigger'   { try { $s = 'Once ' + ([datetime]$t.StartBoundary).ToString('M/d/yyyy h:mm tt') } catch { $s = 'Once' } }
    'MSFT_TaskLogonTrigger'  { $s = 'At logon' }
    'MSFT_TaskBootTrigger'   { $s = 'At startup' }
    default { $s = $cls -replace 'MSFT_Task','' }
  }
  if ($t.Repetition -and $t.Repetition.Interval) {
    $iv = [System.Xml.XmlConvert]::ToTimeSpan($t.Repetition.Interval)
    $ivs = if ($iv.TotalHours -ge 1 -and $iv.Minutes -eq 0) { "$([int]$iv.TotalHours)h" } else { "$([int]$iv.TotalMinutes)m" }
    $s += ", every $ivs"
    if ($t.Repetition.Duration) { $du = [System.Xml.XmlConvert]::ToTimeSpan($t.Repetition.Duration)
      if ($du.Minutes -eq 1) { $du = $du.Add([timespan]::FromMinutes(-1)) }
      try { $s += ' until ' + ([datetime]$t.StartBoundary).Add($du).ToString('h:mm tt') } catch { $s += " for $([math]::Round($du.TotalHours,1))h" } }
  }
  if (-not $t.Enabled) { $s += ' (trigger off)' }
  $s
}
function Get-Args { Get-Content -Raw -LiteralPath $ArgFile | ConvertFrom-Json }
switch ($Action) {
  'status' {
    $a = Get-Args; $out = @()
    foreach ($full in $a.tasks) {
      $p = Split-Full $full
      try {
        $t = Get-ScheduledTask -TaskPath $p.Path -TaskName $p.Name
        $i = $t | Get-ScheduledTaskInfo
        $out += [pscustomobject]@{ full = $full; found = $true; state = "$($t.State)"
          schedule = (@($t.Triggers | % { Describe-Trigger $_ }) -join ' | ')
          action = (@($t.Actions | % { "$($_.Execute) $($_.Arguments)".Trim() }) -join ' | ')
          last = $(if ($i.LastRunTime -and $i.LastRunTime.Year -gt 2000) { $i.LastRunTime.ToString('ddd M/d h:mm tt') } else { '' })
          result = [int64]$i.LastTaskResult
          next = $(if ($i.NextRunTime) { $i.NextRunTime.ToString('ddd M/d h:mm tt') } else { '' })
          runlevel = "$($t.Principal.RunLevel)" }
      } catch { $out += [pscustomobject]@{ full = $full; found = $false; error = "$_" } }
    }
    ConvertTo-Json -InputObject @($out) -Depth 4 -Compress
  }
  'list' {
    $all = Get-ScheduledTask | ? { $_.TaskPath -notlike '\Microsoft\*' } | % { $_.TaskPath + $_.TaskName }
    ConvertTo-Json -InputObject @($all) -Compress
  }
  'enable'  { $p = Split-Full (Get-Args).task; Enable-ScheduledTask  -TaskPath $p.Path -TaskName $p.Name | Out-Null; 'ok' }
  'disable' { $p = Split-Full (Get-Args).task; Disable-ScheduledTask -TaskPath $p.Path -TaskName $p.Name | Out-Null; 'ok' }
  'run'     { $p = Split-Full (Get-Args).task; Start-ScheduledTask   -TaskPath $p.Path -TaskName $p.Name; 'ok' }
  'settrig' {
    $a = Get-Args; $p = Split-Full $a.task
    $days = @($a.days); $all7 = ($days.Count -eq 7)
    $mk = {
      param($at)
      if ($all7) { New-ScheduledTaskTrigger -Daily -At $at } else { New-ScheduledTaskTrigger -Weekly -WeeksInterval 1 -DaysOfWeek $days -At $at }
    }
    $trigs = @()
    if ($a.mode -eq 'times') {
      foreach ($tm in $a.times) { $trigs += & $mk ([datetime]::ParseExact($tm, 'HH:mm', $null)) }
    } else {
      $st = [datetime]::ParseExact($a.start, 'HH:mm', $null); $en = [datetime]::ParseExact($a.end, 'HH:mm', $null)
      $tr = & $mk $st
      $dur = ($en - $st); if ($dur.TotalMinutes -le 0) { throw 'End time must be after start time' }
      # add 1 minute so the end time itself is included as a run
      $rep = (New-ScheduledTaskTrigger -Once -At $st -RepetitionInterval (New-TimeSpan -Minutes ([int]($a.every_hours * 60))) -RepetitionDuration ($dur + (New-TimeSpan -Minutes 1))).Repetition
      $tr.Repetition = $rep; $trigs += $tr
    }
    $before = (Get-ScheduledTask -TaskPath $p.Path -TaskName $p.Name).Triggers | % { Describe-Trigger $_ }
    Set-ScheduledTask -TaskPath $p.Path -TaskName $p.Name -Trigger $trigs | Out-Null
    $after = (Get-ScheduledTask -TaskPath $p.Path -TaskName $p.Name).Triggers | % { Describe-Trigger $_ }
    ConvertTo-Json -Compress @{ before = (@($before) -join ' | '); after = (@($after) -join ' | ') }
  }
}
