<#
.SYNOPSIS
  Registers, inspects, or unregisters the silent Windows Scheduled Task
  `ResearchAtlas-Reconcile` (every 4 hours + at user logon, zero console flash,
  zero LLM token burn).

.EXAMPLE
  powershell.exe -NoProfile -ExecutionPolicy Bypass -File plugin\windows\register-reconcile-task.ps1
  powershell.exe -NoProfile -ExecutionPolicy Bypass -File plugin\windows\register-reconcile-task.ps1 -Status
  powershell.exe -NoProfile -ExecutionPolicy Bypass -File plugin\windows\register-reconcile-task.ps1 -Unregister
#>
[CmdletBinding()]
param(
  [switch]$Status,
  [switch]$Unregister,
  [int]$IntervalMinutes = 240
)

$ErrorActionPreference = 'Stop'
$TaskName = 'ResearchAtlas-Reconcile'
$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$RunnerVbs = Join-Path $ScriptDir 'run-hidden.vbs'

if ($Status) {
  $existing = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
  if (-not $existing) {
    [pscustomobject]@{ registered = $false; taskName = $TaskName } | ConvertTo-Json -Compress
    exit 0
  }
  $info = Get-ScheduledTaskInfo -TaskName $TaskName -ErrorAction SilentlyContinue
  [pscustomobject]@{
    registered = $true
    taskName = $existing.TaskName
    state = [string]$existing.State
    nextRunTime = if ($info) { [string]$info.NextRunTime } else { '' }
    lastRunTime = if ($info) { [string]$info.LastRunTime } else { '' }
    lastTaskResult = if ($info) { $info.LastTaskResult } else { $null }
    action = ($existing.Actions | ForEach-Object { "$($_.Execute) $($_.Arguments)" }) -join '; '
  } | ConvertTo-Json -Compress
  exit 0
}

if ($Unregister) {
  $existing = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
  if ($existing) {
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
    Write-Output "Unregistered scheduled task: $TaskName"
  } else {
    Write-Output "Scheduled task not found: $TaskName"
  }
  exit 0
}

if (-not (Test-Path -LiteralPath $RunnerVbs)) {
  throw "Hidden runner VBS not found at: $RunnerVbs"
}

$wscriptPath = Join-Path $env:WINDIR 'System32\wscript.exe'
$actionArgs = "//B //Nologo `"$RunnerVbs`" reconcile"
$action = New-ScheduledTaskAction -Execute $wscriptPath -Argument $actionArgs

# Trigger 1: Periodic incremental reconciliation (default every 4 hours; live watcher handles real-time changes)
$triggerPeriodic = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes($IntervalMinutes) -RepetitionInterval (New-TimeSpan -Minutes $IntervalMinutes)
# Trigger 2: At current user logon
$currentUser = if ($env:USERDOMAIN) { "$env:USERDOMAIN\$env:USERNAME" } else { $env:USERNAME }
$triggerLogon = New-ScheduledTaskTrigger -AtLogOn -User $currentUser

$settings = New-ScheduledTaskSettingsSet `
  -AllowStartIfOnBatteries `
  -DontStopIfGoingOnBatteries `
  -StartWhenAvailable `
  -Hidden `
  -MultipleInstances IgnoreNew `
  -ExecutionTimeLimit (New-TimeSpan -Minutes 15)

$principal = New-ScheduledTaskPrincipal -UserId $currentUser -LogonType Interactive -RunLevel Limited

try {
  Register-ScheduledTask `
    -TaskName $TaskName `
    -Action $action `
    -Trigger @($triggerPeriodic, $triggerLogon) `
    -Settings $settings `
    -Principal $principal `
    -Description "Silent background incremental reconciliation for Research Atlas local SQLite index (zero console popups, zero LLM tokens)." `
    -Force | Out-Null

  $info = Get-ScheduledTaskInfo -TaskName $TaskName -ErrorAction SilentlyContinue
  [pscustomobject]@{
    ok = $true
    taskName = $TaskName
    intervalMinutes = $IntervalMinutes
    runner = $RunnerVbs
    nextRunTime = if ($info) { [string]$info.NextRunTime } else { '' }
  } | ConvertTo-Json -Compress
} catch {
  [pscustomobject]@{
    ok = $false
    taskName = $TaskName
    error = $_.Exception.Message
  } | ConvertTo-Json -Compress
  exit 1
}
