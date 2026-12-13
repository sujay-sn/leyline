<#
.SYNOPSIS
Registers (or removes) the Windows Task Scheduler task for gplanner: the collector
every 5 minutes (-Collect), or the all-local `gplanner run` once a day.

.DESCRIPTION
-Collect registers "gplanner collect": `gplanner collect --auto` every 5 minutes. Most
calls only ask the app whether a Refresh is waiting and exit without logging. It reads
HoYoLAB once a server day, and again only for a Refresh, at most once every 15 minutes
and 6 times a day, backing off after failures and stopping after refused cookies until
.env is saved again (DESIGN.md, M11b phase 3 plan). The planner on the VM makes the
plan; this PC makes the Notion copy after each collection. Output goes to
logs\collect.log.

Without -Collect it registers "gplanner daily run", the all-local fallback. Task
Scheduler triggers on local time, not UTC. The Asia server resets at 20:00 UTC, which
is 3:00 PM in Boston under EST and 4:00 PM under EDT. A fixed 3:05 PM trigger would
fire an hour before the reset all summer, so the default is 4:10 PM, after the reset
all year (DESIGN.md section 13). Output goes to logs\run.log. Use one task or the
other, not both.

Both run .venv\Scripts\pythonw.exe -m gplanner.cli in the repo folder, so no console
window opens. They run only while you're logged on, so no password is stored. A run
missed while the PC was off or asleep starts as soon as it's back, and a run never
starts while another one is still going.

.PARAMETER Collect
Register the 5-minute collector instead of the daily run.

.PARAMETER At
Local time for the daily run's trigger. Default 16:10.

.PARAMETER TaskName
Name of the task in Task Scheduler. Default "gplanner collect" with -Collect,
otherwise "gplanner daily run".

.PARAMETER WakeToRun
Also wake the PC from sleep to run (daily run only).

.PARAMETER Unregister
Remove the task instead of creating it.

.EXAMPLE
powershell -ExecutionPolicy Bypass -File tools\schedule_windows.ps1 -Collect

.EXAMPLE
powershell -ExecutionPolicy Bypass -File tools\schedule_windows.ps1 -Collect -Unregister
#>
[CmdletBinding()]
param(
    [switch]$Collect,
    [string]$At = "16:10",
    [string]$TaskName = "",
    [switch]$WakeToRun,
    [switch]$Unregister
)

$ErrorActionPreference = "Stop"

if (-not $TaskName) {
    $TaskName = if ($Collect) { "gplanner collect" } else { "gplanner daily run" }
}

if ($Unregister) {
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
    Write-Output "Removed the task '$TaskName'."
    return
}

$Root = Split-Path -Parent $PSScriptRoot
$Pythonw = Join-Path $Root ".venv\Scripts\pythonw.exe"
if (-not (Test-Path $Pythonw)) {
    throw "No $Pythonw. Create the venv and run pip install -e "".[dev]"" first."
}
if (-not (Test-Path (Join-Path $Root ".env"))) {
    throw "No .env in $Root. Copy .env.example and fill it in first."
}

if ($Collect) {
    $Action = New-ScheduledTaskAction -Execute $Pythonw -Argument "-m gplanner.cli collect --auto" `
        -WorkingDirectory $Root
    # From the next 5-minute mark, every 5 minutes with no end. Local clock time with no
    # offset, as below, so the task isn't pinned to a UTC instant.
    $Start = (Get-Date).AddMinutes(5 - ((Get-Date).Minute % 5)).AddSeconds(-(Get-Date).Second)
    $Trigger = New-ScheduledTaskTrigger -Once -At $Start -RepetitionInterval (New-TimeSpan -Minutes 5)
    $Trigger.StartBoundary = $Start.ToString("yyyy-MM-dd'T'HH:mm:ss")
    $Limit = New-TimeSpan -Minutes 20
    $Description = "gplanner: collect from HoYoLAB once a server day or for a Refresh, push it to the app, and copy the plan to Notion."
    $Log = "logs\collect.log"
} else {
    $Action = New-ScheduledTaskAction -Execute $Pythonw -Argument "-m gplanner.cli run" `
        -WorkingDirectory $Root
    $Trigger = New-ScheduledTaskTrigger -Daily -At $At
    # Windows PowerShell can write the start time in UTC ("...T21:10:00Z"), which ticks
    # "Synchronize across time zones" and pins the task to that UTC instant. Write the
    # local clock time with no offset, so it fires at $At local time on both sides of DST.
    $Trigger.StartBoundary = (Get-Date $At).ToString("yyyy-MM-dd'T'HH:mm:ss")
    $Limit = New-TimeSpan -Minutes 30
    $Description = "gplanner: plan the day from HoYoLAB and the app, push it, and copy it to Notion."
    $Log = "logs\run.log"
}

$Settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew `
    -ExecutionTimeLimit $Limit -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -WakeToRun:($WakeToRun -and -not $Collect)
$Principal = New-ScheduledTaskPrincipal -UserId ([Security.Principal.WindowsIdentity]::GetCurrent().Name) `
    -LogonType Interactive -RunLevel Limited

Register-ScheduledTask -TaskName $TaskName -Action $Action -Trigger $Trigger `
    -Settings $Settings -Principal $Principal -Force -Description $Description | Out-Null

$Next = (Get-ScheduledTaskInfo -TaskName $TaskName).NextRunTime
if ($Collect) {
    Write-Output "Registered '$TaskName': every 5 minutes. Next check: $Next."
} else {
    Write-Output "Registered '$TaskName': daily at $At local time. Next run: $Next."
}
Write-Output "Log: $(Join-Path $Root $Log)"
Write-Output "Run it now with: Start-ScheduledTask -TaskName '$TaskName'"
