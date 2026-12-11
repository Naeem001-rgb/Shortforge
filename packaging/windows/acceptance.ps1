# Run from an elevated PowerShell in a disposable, clean Windows x64 VM.
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$Installer,
    [string]$PreviousInstaller,
    [switch]$OpenStudio,
    [switch]$StandardUser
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
    $bins=@((Join-Path $root 'app\python\python.exe'), (Join-Path $root 'app\python\pythonw.exe'))
    $editor=Join-Path $root 'app\data\runtime\concat\v0.2.8\windows\concat.exe'
    $entry=Join-Path $root 'ShortForge.exe'
    Get-CimInstance Win32_Process | Where-Object {
        ($_.ExecutablePath -in $bins -and $_.CommandLine -match '(?:^|\s)-m\s+engine\.desktop(?:_service)?(?:\s|$)') -or
        $_.ExecutablePath -eq $editor -or $_.ExecutablePath -eq $entry
    } | ForEach-Object {
        $owner=Invoke-CimMethod -InputObject $_ -MethodName GetOwnerSid -ErrorAction SilentlyContinue
        if ($owner -and $owner.ReturnValue -eq 0 -and $owner.Sid -eq $identity.User.Value) {
            $stopped=Stop-Process -Id $_.ProcessId -Force -PassThru -ErrorAction SilentlyContinue
            if ($stopped -and -not $stopped.WaitForExit(15000)) { throw 'A disposable ShortForge process did not stop.' }
        }
    }
}
function Write-StartupDiagnostics([string]$python, [string]$stderrPath) {
    # Only the new test's native stderr, installer paths and fixed event names
    # are reported. Never dump environment variables, auth state or user data.
    try {
        $state=Join-Path $env:LOCALAPPDATA 'ShortForge\desktop'
        if (Test-Path -LiteralPath $stderrPath) {
            Get-Content -LiteralPath $stderrPath -Tail 3 | Where-Object {$_ -match '^ShortForge |^Windows could not'} | ForEach-Object {Write-Host "native: $_"}
        }
        foreach ($name in @('startup.log','engine.log')) {
            $p=Join-Path $state $name
            if (Test-Path -LiteralPath $p) {
                Write-Host "$name present ($((Get-Item -LiteralPath $p).Length) bytes)"
                Get-Content -LiteralPath $p -Tail 30 | Where-Object {
                    $_ -match '^\d{4}-\d\d-\d\dT.* (Starting desktop activation|Loopback readiness:|Started pythonw?\.exe engine child|Engine child exited)' -or
                    $_ -match '^ShortForge engine:|^INFO:\s+(Started server process|Waiting for application startup|Application startup complete|Uvicorn running)' -or
                    $_ -match '^ShortForge (was denied|is still starting|could not start|could not finish starting)' -or
                    $_ -match '^Another app is using ShortForge'
                } | ForEach-Object {Write-Host "$name> $_"}
                Get-Content -LiteralPath $p -Tail 60 | ForEach-Object {
                    if ($_ -match '^([A-Za-z_][\w.]*?(Error|Exception))\b') { Write-Host "$name exception type: $($Matches[1])" }
                }
            } else {Write-Host "$name absent"}
        }
        $names=@((Join-Path $root 'ShortForge.exe'),(Join-Path $root 'app\python\python.exe'),(Join-Path $root 'app\python\pythonw.exe'))
        Get-CimInstance Win32_Process | Where-Object {$_.ExecutablePath -in $names} | ForEach-Object {
            Write-Host "Installed process $($_.Name), pid=$($_.ProcessId), parent=$($_.ParentProcessId)"
        }
        Get-NetTCPConnection -LocalPort 8787 -State Listen -ErrorAction SilentlyContinue | ForEach-Object {
            Write-Host "Port 8787 listener pid=$($_.OwningProcess), address=$($_.LocalAddress)"
        }
        if (Test-Path -LiteralPath $python) {
            & $python -IB (Join-Path $PSScriptRoot 'startup_diagnostics.py')
        }
    } catch {Write-Host "Startup diagnostics could not finish ($($_.Exception.GetType().Name))."}
}
function Write-ShortcutDiagnostics {
    foreach ($special in @('CommonPrograms','Programs')) {
        $path=Join-Path ([Environment]::GetFolderPath($special)) 'ShortForge'
        $names=@(Get-ChildItem -LiteralPath $path -Filter '*.lnk' -ErrorAction SilentlyContinue | Where-Object {
            $_.BaseName -in @('ShortForge','Open a previous library','Open the default library')
        } | ForEach-Object {$_.BaseName})
        Write-Host "Menu $special folder exists=$(Test-Path -LiteralPath $path); expected links present=$($names -join ', ')"
    }
    Write-Host "Launcher exists=$(Test-Path -LiteralPath (Join-Path $root 'ShortForge.exe'))"
    foreach ($file in @('install-previous.log','install-current.log')) {
        $log=Join-Path $test $file
        if (Test-Path -LiteralPath $log) {
            Select-String -LiteralPath $log -Pattern 'Component: (?:DesktopShortcut|C(?:OpenLibrary|ChooseLibrary|DefaultLibrary)Shortcut);',
                'Executing op: (?:ShortcutCreate|ShortcutRemove).*ShortForge',
                'Property\(S\): (?:ShortForgeMenu|ProgramMenuFolder|ALLUSERS|WIX_UPGRADE_DETECTED) =',
                'Action start .*: (?:RemoveExistingProducts|CreateFolders|CreateShortcuts|RemoveShortcuts)\.' |
                Select-Object -Last 36 | ForEach-Object {Write-Host "${file}> $($_.Line)"}
        }
    }
}
function Write-InstallDiagnostics {
    # Restrict verbose Windows Installer logs to this package's public product
    # codes, known program components and file actions. Never dump the process
    # environment or customer/account information.
    try {
        $genes=@('shortforge.exe','app/python/python.exe','app/python/pythonw.exe','app/python/python315.dll','app/engine/desktop_service.py','directory/.','directory/app/python','directory/app/engine')
        $sha=[Security.Cryptography.SHA256]::Create()
        try {
            $ids=@($genes | ForEach-Object {
                'C'+([BitConverter]::ToString($sha.ComputeHash([Text.Encoding]::UTF8.GetBytes($_))).Replace('-','').Substring(0,30).ToLowerInvariant())
            })
        } finally {$sha.Dispose()}
        $ids+=@('DesktopRegistration','DesktopShortcut','COpenLibraryShortcut','CChooseLibraryShortcut','CDefaultLibraryShortcut')
        $patterns=@(
            ('Component: ('+($ids -join '|')+');'),
            '(File:|FileCopy\(|FileRemove\().{0,480}\b(ShortForge\.exe|pythonw?\.exe|python315\.dll|desktop_service\.py)\b',
            'Executing op: (ShortcutCreate|ShortcutRemove).{0,300}(ShortForge|LibraryShortcut)',
            'Property\(S\): (ProductCode|ProductVersion|UpgradeCode|ShortForgeMenu|ShortForgeFolder|ProgramFiles64Folder|ALLUSERS|REINSTALLMODE|WIX_UPGRADE_DETECTED|UPGRADINGPRODUCTCODE) =',
            'Action (start|ended) .*: (CostFinalize|InstallInitialize|RemoveExistingProducts|CreateFolders|RemoveFiles|InstallFiles|CreateShortcuts|InstallFinalize)\.'
        )
        $evidence=@(
            foreach ($rel in @('ShortForge.exe','app\desktop-release.json','app\python\python.exe','app\python\pythonw.exe','app\python\python315.dll','app\engine\desktop_service.py','app\extension\dist\dashboard\index.html')) {
                "Installed resource $rel exists=$(Test-Path -LiteralPath (Join-Path $root $rel))"
            }
            foreach ($file in @('install-previous.log','install-current.log','uninstall.log')) {
                $p=Join-Path $test $file
                if (Test-Path -LiteralPath $p) {
                    Select-String -LiteralPath $p -Pattern $patterns | Select-Object -Last 140 | ForEach-Object {
                        $line=$_.Line
                        if ($line.Length -gt 700) {$line=$line.Substring(0,700)}
                        "${file}> $line"
                    }
                }
            }
        )
        $evidence | Set-Content -LiteralPath (Join-Path $test 'installer-component-diagnostics.txt') -Encoding utf8
        $evidence | ForEach-Object {Write-Host $_}
    } catch {Write-Host "Could not finish Windows Installer diagnostics ($($_.Exception.GetType().Name))."}
}
function Check-Program([bool]$save) {
    $exe=Join-Path $root 'ShortForge.exe'
    $python=Join-Path $root 'app\python\python.exe'
    if ($save) {
        foreach ($probe in @('native_account_check.py','native_editor_check.py')) {
            & $python -IB (Join-Path (Split-Path $PSScriptRoot) $probe) --disposable
            if ($LASTEXITCODE -ne 0) { throw "Installed Windows check $probe failed with $LASTEXITCODE" }
        }
    }
    $command=(Get-Item 'Registry::HKEY_LOCAL_MACHINE\SOFTWARE\Classes\shortforge\shell\open\command').GetValue('')
    if ($command -ne ('"'+$exe+'" "%1"')) { throw 'Unexpected protocol registration' }
    $menu=Join-Path ([Environment]::GetFolderPath('CommonPrograms')) 'ShortForge'
    $shell=New-Object -ComObject WScript.Shell
    foreach ($expected in @(
        @{Name='ShortForge';Args=''},
        @{Name='Open a previous library';Args='--choose-library'},
        @{Name='Open the default library';Args='--default-library'}
    )) {
        $path=Join-Path $menu ($expected.Name+'.lnk')
        # The baseline MSI predates the recovery shortcuts. Its original
        # ShortForge registration is still checked during an upgrade test.
        if ($checkingPrevious -and $expected.Args) {continue}
        if (-not (Test-Path -LiteralPath $path)) {
            Write-ShortcutDiagnostics
            throw "All-users shortcut missing: $($expected.Name)"
        }
        $link=$shell.CreateShortcut($path)
        if ($link.TargetPath -ne $exe -or $link.Arguments -ne $expected.Args) {throw "Unexpected target or arguments: $($expected.Name)"}
    }
    # Wait for the desktop entry point itself. Start-Process -Wait also waits
    # for its deliberately long-running engine descendants on Windows.
    $stderrPath=Join-Path $test 'desktop-entry.stderr'
    try {
        & $python -IB (Join-Path $PSScriptRoot 'startup_diagnostics.py') --cold-check
        if ($LASTEXITCODE -ne 0) { throw 'The native cold-start preflight failed.' }
        $launcher=Start-Process -FilePath $exe -ArgumentList '--background' -PassThru -RedirectStandardError $stderrPath
        if (-not $launcher.WaitForExit(90000)) { throw 'The installed desktop entry did not complete within 90 seconds.' }
        if ($launcher.ExitCode -ne 0) { throw "The installed desktop entry returned $($launcher.ExitCode)." }
        $arguments=@('-IB',(Join-Path $PSScriptRoot 'check_runtime.py'),'--workspace',$workspace)
        if ($save) {$arguments += '--save'}
        if ($OpenStudio) {$arguments += '--open-studio'}
        & $python @arguments
        if ($LASTEXITCODE -ne 0) { throw "Installed runtime check failed with $LASTEXITCODE" }
    } catch {
        Write-StartupDiagnostics $python $stderrPath
        throw
    }
}
$checkingPrevious=$false
try {
    if ($before) {
        $checkingPrevious=$true
        Invoke-Msi '/i' $before 'install-previous'
        Check-Program $true
        Stop-TestProcesses
        $checkingPrevious=$false
    }
    Invoke-Msi '/i' $installerPath 'install-current'
    Check-Program (-not $before)
    Stop-TestProcesses
    Check-Program $false
    Stop-TestProcesses
    if ($StandardUser) {
        & (Join-Path $PSScriptRoot 'standard_user.ps1') -InstallRoot $root -ReportDirectory $test
    }
    Invoke-Msi '/x' $installerPath 'uninstall'
    $menu=Join-Path ([Environment]::GetFolderPath('CommonPrograms')) 'ShortForge'
    foreach ($name in @('ShortForge','Open a previous library','Open the default library')) {
        if (Test-Path -LiteralPath (Join-Path $menu ($name+'.lnk'))) {throw "Start menu shortcut remains: $name"}
    }
    if (Test-Path (Join-Path $root 'ShortForge.exe')) { throw 'Program remains after uninstall' }
    if (Test-Path 'Registry::HKEY_LOCAL_MACHINE\SOFTWARE\Classes\shortforge') { throw 'Protocol remains after uninstall' }
    if (-not (Test-Path (Join-Path $workspace 'windows-msi-check.json'))) { throw 'Saved workspace missing after uninstall' }
    Write-Host 'Windows install, open, restart, preservation and uninstall passed.'
} catch {
    Write-InstallDiagnostics
    throw
} finally {
    Stop-TestProcesses
    Write-Host "Test logs and synthetic library: $test"
}
