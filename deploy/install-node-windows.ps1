# Windows: install AIHub node and start it at logon (runs in your desktop session,
# which GUI2TUI's UI Automation backend needs).
#   powershell -ExecutionPolicy Bypass -File install-node-windows.ps1 -Source \\path\to\aihub
param([string]$Source = (Split-Path $PSScriptRoot -Parent))
$dir = "$env:LOCALAPPDATA\aihub"
py -3 -m venv "$dir\.venv"
& "$dir\.venv\Scripts\pip.exe" install -q $Source
& "$dir\.venv\Scripts\aihub.exe" init node
Write-Host "Edit $env:APPDATA\aihub\node.toml (hub, token, workspace, [[gui]] apps), then press Enter."
Read-Host
$action = New-ScheduledTaskAction -Execute "$dir\.venv\Scripts\pythonw.exe" -Argument "-m aihub node"
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$settings = New-ScheduledTaskSettingsSet -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) -ExecutionTimeLimit 0
Register-ScheduledTask -TaskName "AIHub node" -Action $action -Trigger $trigger -Settings $settings -Force | Out-Null
Start-ScheduledTask -TaskName "AIHub node"
Write-Host "AIHub node is running and will start at every logon."
