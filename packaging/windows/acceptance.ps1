# Run from an elevated PowerShell in a disposable, clean Windows x64 VM.
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$Installer,
    [string]$PreviousInstaller,
    [switch]$OpenStudio
)
$ErrorActionPreference = 'Stop'
$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
$principal = New-Object Security.Principal.WindowsPrincipal($identity)
if (-not [Environment]::Is64BitOperatingSystem -or -not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw 'This machine-wide install test requires an elevated x64 Windows test runner.'
}
$programs = $env:ProgramW6432
if (-not $programs) { $programs = $env:ProgramFiles }
$root = Join-Path $programs 'ShortForge'
if (Test-Path $root) { throw 'Use a clean test machine. ShortForge is already installed here.' }
$installerPath=(Resolve-Path $Installer).Path
$before=$null
if ($PreviousInstaller) { $before=(Resolve-Path $PreviousInstaller).Path }
$test=Join-Path ([IO.Path]::GetTempPath()) ('shortforge-msi-'+[guid]::NewGuid().ToString('N'))
$workspace=Join-Path $test 'workspace'
New-Item -ItemType Directory -Path $workspace -Force | Out-Null
$env:SHORTFORGE_DATA_DIR=$workspace
$env:SHORTFORGE_LOCAL_ONLY='1'
$env:SHORTFORGE_LOCAL_PASSWORD=[guid]::NewGuid().ToString('N')
Remove-Item Env:SUPABASE_URL, Env:SUPABASE_PUBLISHABLE_KEY -ErrorAction SilentlyContinue
function Invoke-Msi([string]$operation,[string]$item,[string]$step) {
    $log=Join-Path $test ($step+'.log')
    $process=Start-Process -FilePath "$env:SystemRoot\System32\msiexec.exe" -ArgumentList "$operation `"$item`" /qn /norestart /l*v `"$log`"" -Wait -PassThru
    if ($process.ExitCode -ne 0) { throw "$step returned $($process.ExitCode). See $log" }
}
function Stop-TestProcesses {
    $bin=Join-Path $root 'app\python\pythonw.exe'
    $editor=Join-Path $root 'app\data\runtime\concat\v0.2.8\windows\concat.exe'
    Get-CimInstance Win32_Process | Where-Object {
        ($_.ExecutablePath -eq $bin -and $_.CommandLine -match 'engine\.desktop_service') -or $_.ExecutablePath -eq $editor
    } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
}
function Check-Program([bool]$save) {
    $exe=Join-Path $root 'ShortForge.exe'
    $python=Join-Path $root 'app\python\python.exe'
    $command=(Get-Item 'Registry::HKEY_LOCAL_MACHINE\SOFTWARE\Classes\shortforge\shell\open\command').GetValue('')
    if ($command -ne ('"'+$exe+'" "%1"')) { throw 'Unexpected protocol registration' }
    $lnk=Join-Path ([Environment]::GetFolderPath('CommonPrograms')) 'ShortForge\ShortForge.lnk'
    if (-not (Test-Path -LiteralPath $lnk)) { throw 'All-users Start menu entry missing' }
    $link=(New-Object -ComObject WScript.Shell).CreateShortcut($lnk)
    if ($link.TargetPath -ne $exe) { throw 'Wrong Start menu target' }
    # Wait for the desktop entry point itself. Start-Process -Wait also waits
    # for its deliberately long-running engine descendants on Windows.
    $launcher=Start-Process -FilePath $exe -ArgumentList '--background' -PassThru
    if (-not $launcher.WaitForExit(15000) -or $launcher.ExitCode -ne 0) {
        throw 'The installed desktop executable did not start successfully.'
    }
    $arguments=@('-IB',(Join-Path $PSScriptRoot 'check_runtime.py'),'--workspace',$workspace)
    if ($save) {$arguments += '--save'}
    if ($OpenStudio) {$arguments += '--open-studio'}
    & $python @arguments
    if ($LASTEXITCODE -ne 0) { throw "Installed runtime check failed with $LASTEXITCODE" }
}
try {
    if ($before) {
        Invoke-Msi '/i' $before 'install-previous'
        Check-Program $true
        Stop-TestProcesses
    }
    Invoke-Msi '/i' $installerPath 'install-current'
    Check-Program (-not $before)
    Stop-TestProcesses
    Check-Program $false
    Stop-TestProcesses
    Invoke-Msi '/x' $installerPath 'uninstall'
    if (Test-Path (Join-Path $root 'ShortForge.exe')) { throw 'Program remains after uninstall' }
    if (Test-Path 'Registry::HKEY_LOCAL_MACHINE\SOFTWARE\Classes\shortforge') { throw 'Protocol remains after uninstall' }
    if (-not (Test-Path (Join-Path $workspace 'windows-msi-check.json'))) { throw 'Saved workspace missing after uninstall' }
    Write-Host 'Windows install, open, restart, preservation and uninstall passed.'
} finally {
    Stop-TestProcesses
    Write-Host "Test logs and synthetic library: $test"
}
