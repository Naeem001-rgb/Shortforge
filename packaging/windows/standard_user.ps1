# Run only inside the disposable, elevated MSI acceptance job after the admin
# engine has stopped. All credentials, accounts and profile data here are synthetic.
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$InstallRoot,
    [Parameter(Mandatory = $true)][string]$ReportDirectory
)
$ErrorActionPreference='Stop'
$nonce=[guid]::NewGuid().ToString('N')
$name='sfqa'+$nonce.Substring(0,12)
$userId=$null
$worker=$null
$task=$null
$run=Join-Path ([Environment]::GetFolderPath('CommonApplicationData')) "ShortForge-CI-$nonce"
$madeRun=$false
$cleanup=@()
$python=Join-Path $InstallRoot 'app\python\python.exe'
if (-not (Test-Path -LiteralPath $python)) { throw 'Install the machine-wide MSI before the standard-user check.' }
if (Get-NetTCPConnection -State Listen -LocalPort 8787 -ErrorAction SilentlyContinue) { throw 'Standard-user test requires the admin engine to be stopped.' }

function Grant-TestDirectory([string]$dir,[Security.Principal.SecurityIdentifier]$sid,[Security.AccessControl.FileSystemRights]$rights) {
    $acl=Get-Acl -LiteralPath $dir
    $acl.SetAccessRuleProtection($true,$false)
    foreach ($rule in @($acl.Access)) { $acl.RemoveAccessRuleSpecific($rule) }
    foreach ($systemSid in @('S-1-5-18','S-1-5-32-544')) {
        $principal=[Security.Principal.SecurityIdentifier]::new($systemSid)
        $acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new($principal,'FullControl','ContainerInherit,ObjectInherit','None','Allow'))
    }
    $acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new($sid,$rights,'ContainerInherit,ObjectInherit','None','Allow'))
    Set-Acl -LiteralPath $dir -AclObject $acl
}
function Stop-SyntheticProcesses([string]$sid,[string]$accountName) {
    # Every process of this newly created account belongs to this one test.
    # Hold an OS handle across the SID check so PID reuse cannot kill another user.
    Get-Process -IncludeUserName -ErrorAction SilentlyContinue | Where-Object { $_.UserName -eq $accountName } | ForEach-Object {
        $p=$_
        try {
            $null=$p.Handle
            $info=Get-CimInstance Win32_Process -Filter "ProcessId=$($p.Id)"
            if ($info) {
                $owner=Invoke-CimMethod -InputObject $info -MethodName GetOwnerSid
                if ($owner.ReturnValue -eq 0 -and $owner.Sid -eq $sid) {
                    $p.Kill()
                    $null=$p.WaitForExit(10000)
                }
            }
        } catch { if (-not $p.HasExited) { Write-Host "Synthetic process cleanup: $($_.Exception.GetType().Name)" } }
    }
}
try {
    $plain='aQ9!'+[guid]::NewGuid().ToString('N')
    $secret=ConvertTo-SecureString $plain -AsPlainText -Force
    $created=New-LocalUser -Name $name -Password $secret -AccountExpires ((Get-Date).AddHours(2)) -Description "SF QA $nonce"
    $userId=$created.SID
    $account="$env:COMPUTERNAME\$name"
    # An ordinary Users membership gives this fresh account its normal local rights.
    # A CI secondary logon can precede the user's first interactive sign-in.
    # Have the Windows profile service provision the normal OS profile first.
    Add-Type -TypeDefinition @'
using System.Runtime.InteropServices;
using System.Text;
public static class ShortForgeQAProfile {
    [DllImport("userenv.dll", CharSet=CharSet.Unicode)]
    public static extern int CreateProfile(string sid, string name, StringBuilder path, uint length);
}
'@
    $profileBuffer=[Text.StringBuilder]::new(260)
    $hr=[ShortForgeQAProfile]::CreateProfile($userId.Value,$name,$profileBuffer,260)
    if ($hr -ne 0 -and $hr -ne -2147024713) {Write-Host "The profile service will initialize the disposable profile through LoadUserProfile ($hr)."}
    $users=[Security.Principal.SecurityIdentifier]::new('S-1-5-32-545')
    if (-not (Get-LocalGroupMember -SID $users | Where-Object {$_.SID.Value -eq $userId.Value})) {
        Add-LocalGroupMember -SID $users -Member $created
    }
    New-Item -ItemType Directory -Path $run | Out-Null
    $madeRun=$true
    Grant-TestDirectory $run $userId 'ReadAndExecute'
    $out=Join-Path $run 'result'
    New-Item -ItemType Directory -Path $out | Out-Null
    Grant-TestDirectory $out $userId 'Modify'
    foreach ($f in @('standard_buyer.py','check_runtime.py')) {
        Copy-Item -LiteralPath (Join-Path $PSScriptRoot $f) -Destination $run
    }
    $report=Join-Path $out 'standard-user-result.json'
    $entry=Join-Path $run 'standard_buyer.py'
    $argv="-IB `"$entry`" --sid $($userId.Value) --name $name --report `"$report`""
    $credential=[pscredential]::new($account,$secret)
    $how='secondary logon with loaded profile'
    try {
        $worker=Start-Process -FilePath $python -ArgumentList $argv -WorkingDirectory $run -Credential $credential -LoadUserProfile -WindowStyle Hidden -PassThru
    } catch {
        # Some hosted agents disallow CreateProcessWithLogonW. An on-demand
        # local password-logon task supplies the same limited account/profile.
        # Neither path changes execution policy, browser settings or services.
        Write-Host "Secondary logon unavailable ($($_.Exception.GetType().Name)); trying a local limited task."
        $how='limited scheduled password logon'
        $label="ShortForge-acceptance-$nonce"
        $action=New-ScheduledTaskAction -Execute $python -Argument $argv -WorkingDirectory $run
        $limits=New-ScheduledTaskSettingsSet -ExecutionTimeLimit (New-TimeSpan -Minutes 5)
        $null=Register-ScheduledTask -TaskName $label -Action $action -Settings $limits -User $account -Password $plain -RunLevel Limited
        $task=$label
        Start-ScheduledTask -TaskName $task
    }
    $plain=$null
    Write-Host "Standard-user launch used $how."
    if ($worker) {
        if (-not $worker.WaitForExit(285000)) { throw 'The standard-user protocol test timed out in its logon session.' }
        $exitCode=$worker.ExitCode
    } else {
        $until=(Get-Date).AddMinutes(5)
        do {
            Start-Sleep -Milliseconds 500
            $job=Get-ScheduledTask -TaskName $task
            $status=Get-ScheduledTaskInfo -TaskName $task
        } until (($job.State -ne 'Running' -and ($status.LastRunTime.Year -gt 2000)) -or (Get-Date) -ge $until)
        if ($job.State -eq 'Running' -or $status.LastRunTime.Year -le 2000) { throw 'The limited local task did not finish in its logon session.' }
        $exitCode=$status.LastTaskResult
    }
    if (-not (Test-Path -LiteralPath $report)) {
        throw "The standard user could not run its installed interpreter or load its profile (exit $exitCode, $how). No personal desktop or browser policy was changed."
    }
    $receipt=Get-Content -Raw -LiteralPath $report | ConvertFrom-Json
    Copy-Item -LiteralPath $report -Destination (Join-Path $ReportDirectory 'standard-user-result.json')
    Write-Host "Standard-user protocol: stage=$($receipt.stage); session=$($receipt.session); interactive=$($receipt.interactive); Explorer in session=$($receipt.explorer_in_session); verified cold activations=$($receipt.cold_activations)."
    if ($exitCode -ne 0 -or -not $receipt.ok -or -not $receipt.standard_user -or -not $receipt.default_profile -or $receipt.cold_activations -ne 2) {
        throw "Standard-user protocol check failed: $($receipt.failure) (Windows code $($receipt.winerror), worker exit $exitCode)."
    }
    Write-Host 'Standard user opened its private library through the installed URI, saved a clip, stopped its own engine and reopened the original footage through the URI.'
} finally {
    if ($task) {
        try {
            if ((Get-ScheduledTask -TaskName $task).State -eq 'Running') {Stop-ScheduledTask -TaskName $task}
            Unregister-ScheduledTask -TaskName $task -Confirm:$false
        } catch {$cleanup+='temporary task'}
    }
    if ($worker) {$worker.Dispose()}
    if ($userId) {
        try {
            Stop-SyntheticProcesses $userId.Value "$env:COMPUTERNAME\$name"
            # Delete through the profile provider by SID; never guess a profile path.
            for ($i=0;$i -lt 15;$i++) {
                $profile=Get-CimInstance Win32_UserProfile -Filter "SID='$($userId.Value)'"
                if (-not $profile -or -not $profile.Loaded) {break}
                Start-Sleep -Seconds 1
            }
            if ($profile) {
                if ($profile.Special -or $profile.Loaded) {throw 'Synthetic profile still loading or in use'}
                Remove-CimInstance -InputObject $profile
            }
        } catch {$cleanup+='temporary profile'}
        try {Remove-LocalUser -SID $userId} catch {$cleanup+='temporary account'}
    }
    if ($madeRun) {
        try {Remove-Item -LiteralPath $run -Recurse -Force} catch {$cleanup+='temporary harness'}
    }
    if ($cleanup.Count) {throw ('Standard-user test cleanup needs attention: '+($cleanup -join ', '))}
}
