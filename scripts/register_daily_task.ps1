# Registers (or updates) the Windows scheduled task that runs the job agent once a day.
#   powershell -ExecutionPolicy Bypass -File scripts\register_daily_task.ps1            # at daily.run_at (09:30)
#   powershell -ExecutionPolicy Bypass -File scripts\register_daily_task.ps1 -At 08:00
#   powershell -ExecutionPolicy Bypass -File scripts\register_daily_task.ps1 -Remove
# Runs only while you are signed in to Windows (the LinkedIn step opens Chrome). If the laptop was off or asleep
# at that time, it runs as soon as possible afterwards. It only sends what you marked Y in the tracker.
param([string]$Mode = "agents", 
    [string]$At = "09:30",
    [switch]$Remove
)
$ErrorActionPreference = "Stop"
$name = "Job Application Agent - daily run"
$root = Split-Path -Parent $PSScriptRoot

if ($Remove) {
    Unregister-ScheduledTask -TaskName $name -Confirm:$false
    Write-Output "Removed the scheduled task '$name'."
    return
}

$python = Join-Path $root ".venv\Scripts\python.exe"
if (-not (Test-Path $python)) { throw "Python not found at $python" }

$action = New-ScheduledTaskAction -Execute $python -Argument "main.py --mode $Mode" -WorkingDirectory $root
$trigger = New-ScheduledTaskTrigger -Daily -At $At
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -WakeToRun -DontStopIfGoingOnBatteries `
    -AllowStartIfOnBatteries -ExecutionTimeLimit (New-TimeSpan -Hours 3) -MultipleInstances IgnoreNew
$principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType Interactive -RunLevel Limited

Register-ScheduledTask -TaskName $name -Action $action -Trigger $trigger -Settings $settings -Principal $principal `
    -Description "Daily job agent run: replies, approved sends, new drafts, summary email. Folder: $root" -Force | Out-Null
$t = Get-ScheduledTask -TaskName $name
Write-Output "Scheduled '$name' daily at $At (state: $($t.State)). Next run: $((Get-ScheduledTaskInfo -TaskName $name).NextRunTime)"
