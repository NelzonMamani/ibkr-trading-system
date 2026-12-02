$ErrorActionPreference = 'Stop'
$name = 'ROSS_PAPER_OFFLINE_CHECK_ONLY_DECEMBER_2026.ps1'
$runner = Join-Path $env:RUNNER_TEMP $name
$git = (Get-Command git.exe -CommandType Application | Select-Object -First 1).Source
$python = (Get-Command python.exe -CommandType Application | Select-Object -First 1).Source
$copy = 'import pathlib, subprocess, sys; pathlib.Path(sys.argv[1]).write_bytes(subprocess.check_output(sys.argv[2:]))'
& $python -I -B -c $copy $runner $git -C $env:GITHUB_WORKSPACE cat-file blob "HEAD:.github/ross-paper-check-only/$name"
if ($LASTEXITCODE -ne 0) { throw 'EXACT_LAUNCHER_BYTES_UNAVAILABLE' }
Write-Host ('Native PowerShell version: ' + $PSVersionTable.PSVersion)
Write-Host ('Exact launcher SHA256: ' + (Get-FileHash -LiteralPath $runner -Algorithm SHA256).Hash)
$tokens = $null
$errors = $null
$null = [System.Management.Automation.Language.Parser]::ParseFile($runner, [ref]$tokens, [ref]$errors)
if ($errors.Count) { throw 'NATIVE_LAUNCHER_PARSE_FAILED' }
$stdout = @(& $runner)
if ($stdout.Count -ne 1) { throw 'EXPECTED_ONE_SANITIZED_RECEIPT' }
$report = $stdout[0] | ConvertFrom-Json
Write-Host $stdout[0]
if ($report.status -cne 'PAPER_RELEASE_OFFLINE_PREFLIGHT_BLOCKED' -or
    $report.native_acceptance -cne 'PENDING' -or $report.paper_ready -isnot [bool] -or $report.paper_ready) {
    throw 'EXPECTED_FALSE_READINESS'
}
$verified = [ordered]@{
    sdk = 'VERIFIED'
    process_inventory = 'CLEAR_AT_CHECK_TIME'
    calendar = 'HASH_AND_FORMAT_VERIFIED'
    opening_envelope = 'VERIFIED_FOR_PLAN'
}
foreach ($check in $verified.Keys) {
    if ($report.checks.$check -cne $verified[$check]) { throw "CHECK_FAILED: $check" }
}
$expected = @('account_format','state_files','entry_fee','current_volume_witness') | Sort-Object
if ((@($report.blocked_checks | Sort-Object) -join ',') -cne ($expected -join ',')) {
    throw 'UNEXPECTED_OFFLINE_BLOCKER_SET'
}
$source = Join-Path $env:USERPROFILE 'PycharmProjectsDec2025\ibkr-trading-system'
$worktrees = @(& $git -C $source worktree list --porcelain)
if ($LASTEXITCODE -ne 0 -or @($worktrees | Where-Object { $_ -like 'worktree *' }).Count -ne 1) {
    throw 'TEMPORARY_WORKTREE_NOT_CLEANED'
}
Write-Host 'ROSS_PAPER_NATIVE_CHECK_ONLY_VERIFIED'

$sdk = Get-ChildItem -LiteralPath 'C:\tmp' -Directory -Filter 'ross-paper-ci-*' | Select-Object -First 1
$otherPython = Join-Path $sdk.FullName 'venv\Scripts\python.exe'
$otherOperator = Join-Path $env:RUNNER_TEMP 'ross_paper_release_operator.py'
$ready = Join-Path $env:RUNNER_TEMP 'ross-inventory-competing-ready'
$stop = Join-Path $env:RUNNER_TEMP 'ross-inventory-competing-stop'
@'
from pathlib import Path
import sys
import time

ready, stop = map(Path, sys.argv[1:])
ready.touch()
deadline = time.monotonic() + 45
while not stop.exists() and time.monotonic() < deadline:
    time.sleep(0.05)
'@ | Set-Content -LiteralPath $otherOperator -Encoding ASCII
$otherArgs = '-I -B "{0}" "{1}" "{2}"' -f $otherOperator, $ready, $stop
$other = Start-Process -FilePath $otherPython -ArgumentList $otherArgs -PassThru
try {
    $watch = [Diagnostics.Stopwatch]::StartNew()
    while (!(Test-Path -LiteralPath $ready) -and $watch.Elapsed.TotalSeconds -lt 8 -and !$other.HasExited) {
        Start-Sleep -Milliseconds 100
    }
    if (!(Test-Path -LiteralPath $ready) -or $other.HasExited) { throw 'COMPETING_CONTROLLER_FIXTURE_UNAVAILABLE' }
    $blocked = @(& $runner)
    if ($blocked.Count -ne 1) { throw 'EXPECTED_COMPETING_CONTROLLER_RECEIPT' }
    $report = $blocked[0] | ConvertFrom-Json
    if ($report.checks.process_inventory -cne 'PAPER_RELEASE_EXCLUSIVE_PROCESS_CHECK_FAILED' -or $report.paper_ready) {
        throw 'COMPETING_CONTROLLER_WAS_NOT_REFUSED'
    }
    Write-Host 'ROSS_PAPER_COMPETING_CONTROLLER_REFUSED'
} finally {
    $null = New-Item -ItemType File -Path $stop -Force
    $null = $other.WaitForExit(5000)
}
