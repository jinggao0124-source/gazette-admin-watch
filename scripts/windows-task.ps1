param([ValidateSet("Install", "Remove")][string]$Action = "Install")
$ErrorActionPreference = "Stop"
try {
    $root = Split-Path -Parent $PSScriptRoot
    $python = Join-Path $root ".venv\Scripts\pythonw.exe"
    $sha = [System.Security.Cryptography.SHA256]::Create()
    $hash = [BitConverter]::ToString($sha.ComputeHash([Text.Encoding]::UTF8.GetBytes($root.ToLowerInvariant()))).Replace("-", "").Substring(0, 12)
    $name = "GazetteAdminWatch-$hash"
    if ($Action -eq "Remove") {
        Unregister-ScheduledTask -TaskName $name -Confirm:$false
        Write-Host "Automatic update task removed."
        exit 0
    }
    if (!(Test-Path $python) -or !(Test-Path (Join-Path $root "settings.json"))) {
        throw "Please finish setup.bat first."
    }
    $user = [Security.Principal.WindowsIdentity]::GetCurrent().Name
    $job = New-ScheduledTaskAction -Execute $python -Argument "-m gazette_admin.windows scheduled" -WorkingDirectory $root
    $hourly = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Hours 1)
    $logon = New-ScheduledTaskTrigger -AtLogOn -User $user
    $settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Hours 11) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
    $principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
    Register-ScheduledTask -TaskName $name -Action $job -Trigger @($hourly, $logon) -Settings $settings -Principal $principal -Description "Gazette 2410 history and weekly updates, UK overnight window only." -Force | Out-Null
    Write-Host "Installed: $name"
    Write-Host "Keep the computer awake, online and logged in during UK night hours."
} catch {
    Write-Host "Task setup failed: $($_.Exception.Message)"
    Write-Host "If scripts are blocked, see WINDOWS-GUIDE-ZH.md for the manual Task Scheduler method."
    exit 1
}
