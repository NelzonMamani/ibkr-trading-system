# Ross P01 December offline preflight with Windows PowerShell 5.1.
& {
$ErrorActionPreference = 'Stop'
if ($PSVersionTable.PSEdition -ne 'Desktop' -or $PSVersionTable.PSVersion.Major -ne 5 -or
    $PSVersionTable.PSVersion.Minor -ne 1) { throw 'PAPER_RELEASE_WINDOWS_POWERSHELL_51_REQUIRED' }
if (@(Get-ChildItem Env: | Where-Object { $_.Name -like 'GIT_*' }).Count) {
    throw 'PAPER_RELEASE_INHERITED_GIT_CONFIGURATION'
}
$releaseCommit = 'ffc89d01035c599214f7d1fdec6b435d242b34c1'
$releaseTree = '9956be7cb54cfa7972c67d40ff907c26855267da'
$calendarSha = '32724b6a42ab9ecf55bfd4172b2ce23ddaf495262975f468838ff5e829875eea'
$calendarBytes = [Convert]::FromBase64String('ewogICJjb3ZlcmFnZSI6IHsKICAgICJzY2hlbWEiOiAibWFya2V0LnNlc3Npb25fY292ZXJhZ2UudjEiLAogICAgImF1dGhvcml0eSI6ICJOQVNEQVEiLAogICAgInNvdXJjZV91cmwiOiAiaHR0cHM6Ly93d3cubmFzZGFxLmNvbS9tYXJrZXQtYWN0aXZpdHkvc3RvY2stbWFya2V0LWhvbGlkYXktc2NoZWR1bGUiLAogICAgInZlcnNpb24iOiAib2ZmaWNpYWwtdXMtZXF1aXRpZXMtMjAyNi1kZWNlbWJlci1yb3NzLXBhcGVyLXYxIiwKICAgICJyZXZpZXdfcmVmZXJlbmNlIjogIjIwMjYtMTItMDEgb2ZmbGluZSBOYXNkYXEgYW5kIE5ZU0UgVS5TLiBlcXVpdGllcyBzY2hlZHVsZSByZXZpZXcuIE5vdmVtYmVyIDMwIGlzIHRoZSBwcmlvci1zZXNzaW9uIGFuY2hvci4iLAogICAgImRheXMiOiB7CiAgICAgICIyMDI2LTExLTMwIjogewogICAgICAgICJzdGF0dXMiOiAiT1BFTiIsCiAgICAgICAgInByZV9zdGFydCI6ICIwNDowMCIsCiAgICAgICAgInJ0aF9vcGVuIjogIjA5OjMwIiwKICAgICAgICAicnRoX2Nsb3NlIjogIjE2OjAwIiwKICAgICAgICAib3BlbmluZ19lbmQiOiAiMTA6MzAiCiAgICAgIH0sCiAgICAgICIyMDI2LTEyLTAxIjogewogICAgICAgICJzdGF0dXMiOiAiT1BFTiIsCiAgICAgICAgInByZV9zdGFydCI6ICIwNDowMCIsCiAgICAgICAgInJ0aF9vcGVuIjogIjA5OjMwIiwKICAgICAgICAicnRoX2Nsb3NlIjogIjE2OjAwIiwKICAgICAgICAib3BlbmluZ19lbmQiOiAiMTA6MzAiCiAgICAgIH0sCiAgICAgICIyMDI2LTEyLTAyIjogewogICAgICAgICJzdGF0dXMiOiAiT1BFTiIsCiAgICAgICAgInByZV9zdGFydCI6ICIwNDowMCIsCiAgICAgICAgInJ0aF9vcGVuIjogIjA5OjMwIiwKICAgICAgICAicnRoX2Nsb3NlIjogIjE2OjAwIiwKICAgICAgICAib3BlbmluZ19lbmQiOiAiMTA6MzAiCiAgICAgIH0sCiAgICAgICIyMDI2LTEyLTAzIjogewogICAgICAgICJzdGF0dXMiOiAiT1BFTiIsCiAgICAgICAgInByZV9zdGFydCI6ICIwNDowMCIsCiAgICAgICAgInJ0aF9vcGVuIjogIjA5OjMwIiwKICAgICAgICAicnRoX2Nsb3NlIjogIjE2OjAwIiwKICAgICAgICAib3BlbmluZ19lbmQiOiAiMTA6MzAiCiAgICAgIH0sCiAgICAgICIyMDI2LTEyLTA0IjogewogICAgICAgICJzdGF0dXMiOiAiT1BFTiIsCiAgICAgICAgInByZV9zdGFydCI6ICIwNDowMCIsCiAgICAgICAgInJ0aF9vcGVuIjogIjA5OjMwIiwKICAgICAgICAicnRoX2Nsb3NlIjogIjE2OjAwIiwKICAgICAgICAib3BlbmluZ19lbmQiOiAiMTA6MzAiCiAgICAgIH0sCiAgICAgICIyMDI2LTEyLTA1IjogewogICAgICAgICJzdGF0dXMiOiAiQ0xPU0VEIiwKICAgICAgICAicmVhc29uIjogIndlZWtlbmQiCiAgICAgIH0sCiAgICAgICIyMDI2LTEyLTA2IjogewogICAgICAgICJzdGF0dXMiOiAiQ0xPU0VEIiwKICAgICAgICAicmVhc29uIjogIndlZWtlbmQiCiAgICAgIH0sCiAgICAgICIyMDI2LTEyLTA3IjogewogICAgICAgICJzdGF0dXMiOiAiT1BFTiIsCiAgICAgICAgInByZV9zdGFydCI6ICIwNDowMCIsCiAgICAgICAgInJ0aF9vcGVuIjogIjA5OjMwIiwKICAgICAgICAicnRoX2Nsb3NlIjogIjE2OjAwIiwKICAgICAgICAib3BlbmluZ19lbmQiOiAiMTA6MzAiCiAgICAgIH0sCiAgICAgICIyMDI2LTEyLTA4IjogewogICAgICAgICJzdGF0dXMiOiAiT1BFTiIsCiAgICAgICAgInByZV9zdGFydCI6ICIwNDowMCIsCiAgICAgICAgInJ0aF9vcGVuIjogIjA5OjMwIiwKICAgICAgICAicnRoX2Nsb3NlIjogIjE2OjAwIiwKICAgICAgICAib3BlbmluZ19lbmQiOiAiMTA6MzAiCiAgICAgIH0sCiAgICAgICIyMDI2LTEyLTA5IjogewogICAgICAgICJzdGF0dXMiOiAiT1BFTiIsCiAgICAgICAgInByZV9zdGFydCI6ICIwNDowMCIsCiAgICAgICAgInJ0aF9vcGVuIjogIjA5OjMwIiwKICAgICAgICAicnRoX2Nsb3NlIjogIjE2OjAwIiwKICAgICAgICAib3BlbmluZ19lbmQiOiAiMTA6MzAiCiAgICAgIH0sCiAgICAgICIyMDI2LTEyLTEwIjogewogICAgICAgICJzdGF0dXMiOiAiT1BFTiIsCiAgICAgICAgInByZV9zdGFydCI6ICIwNDowMCIsCiAgICAgICAgInJ0aF9vcGVuIjogIjA5OjMwIiwKICAgICAgICAicnRoX2Nsb3NlIjogIjE2OjAwIiwKICAgICAgICAib3BlbmluZ19lbmQiOiAiMTA6MzAiCiAgICAgIH0sCiAgICAgICIyMDI2LTEyLTExIjogewogICAgICAgICJzdGF0dXMiOiAiT1BFTiIsCiAgICAgICAgInByZV9zdGFydCI6ICIwNDowMCIsCiAgICAgICAgInJ0aF9vcGVuIjogIjA5OjMwIiwKICAgICAgICAicnRoX2Nsb3NlIjogIjE2OjAwIiwKICAgICAgICAib3BlbmluZ19lbmQiOiAiMTA6MzAiCiAgICAgIH0sCiAgICAgICIyMDI2LTEyLTEyIjogewogICAgICAgICJzdGF0dXMiOiAiQ0xPU0VEIiwKICAgICAgICAicmVhc29uIjogIndlZWtlbmQiCiAgICAgIH0sCiAgICAgICIyMDI2LTEyLTEzIjogewogICAgICAgICJzdGF0dXMiOiAiQ0xPU0VEIiwKICAgICAgICAicmVhc29uIjogIndlZWtlbmQiCiAgICAgIH0sCiAgICAgICIyMDI2LTEyLTE0IjogewogICAgICAgICJzdGF0dXMiOiAiT1BFTiIsCiAgICAgICAgInByZV9zdGFydCI6ICIwNDowMCIsCiAgICAgICAgInJ0aF9vcGVuIjogIjA5OjMwIiwKICAgICAgICAicnRoX2Nsb3NlIjogIjE2OjAwIiwKICAgICAgICAib3BlbmluZ19lbmQiOiAiMTA6MzAiCiAgICAgIH0sCiAgICAgICIyMDI2LTEyLTE1IjogewogICAgICAgICJzdGF0dXMiOiAiT1BFTiIsCiAgICAgICAgInByZV9zdGFydCI6ICIwNDowMCIsCiAgICAgICAgInJ0aF9vcGVuIjogIjA5OjMwIiwKICAgICAgICAicnRoX2Nsb3NlIjogIjE2OjAwIiwKICAgICAgICAib3BlbmluZ19lbmQiOiAiMTA6MzAiCiAgICAgIH0sCiAgICAgICIyMDI2LTEyLTE2IjogewogICAgICAgICJzdGF0dXMiOiAiT1BFTiIsCiAgICAgICAgInByZV9zdGFydCI6ICIwNDowMCIsCiAgICAgICAgInJ0aF9vcGVuIjogIjA5OjMwIiwKICAgICAgICAicnRoX2Nsb3NlIjogIjE2OjAwIiwKICAgICAgICAib3BlbmluZ19lbmQiOiAiMTA6MzAiCiAgICAgIH0sCiAgICAgICIyMDI2LTEyLTE3IjogewogICAgICAgICJzdGF0dXMiOiAiT1BFTiIsCiAgICAgICAgInByZV9zdGFydCI6ICIwNDowMCIsCiAgICAgICAgInJ0aF9vcGVuIjogIjA5OjMwIiwKICAgICAgICAicnRoX2Nsb3NlIjogIjE2OjAwIiwKICAgICAgICAib3BlbmluZ19lbmQiOiAiMTA6MzAiCiAgICAgIH0sCiAgICAgICIyMDI2LTEyLTE4IjogewogICAgICAgICJzdGF0dXMiOiAiT1BFTiIsCiAgICAgICAgInByZV9zdGFydCI6ICIwNDowMCIsCiAgICAgICAgInJ0aF9vcGVuIjogIjA5OjMwIiwKICAgICAgICAicnRoX2Nsb3NlIjogIjE2OjAwIiwKICAgICAgICAib3BlbmluZ19lbmQiOiAiMTA6MzAiCiAgICAgIH0sCiAgICAgICIyMDI2LTEyLTE5IjogewogICAgICAgICJzdGF0dXMiOiAiQ0xPU0VEIiwKICAgICAgICAicmVhc29uIjogIndlZWtlbmQiCiAgICAgIH0sCiAgICAgICIyMDI2LTEyLTIwIjogewogICAgICAgICJzdGF0dXMiOiAiQ0xPU0VEIiwKICAgICAgICAicmVhc29uIjogIndlZWtlbmQiCiAgICAgIH0sCiAgICAgICIyMDI2LTEyLTIxIjogewogICAgICAgICJzdGF0dXMiOiAiT1BFTiIsCiAgICAgICAgInByZV9zdGFydCI6ICIwNDowMCIsCiAgICAgICAgInJ0aF9vcGVuIjogIjA5OjMwIiwKICAgICAgICAicnRoX2Nsb3NlIjogIjE2OjAwIiwKICAgICAgICAib3BlbmluZ19lbmQiOiAiMTA6MzAiCiAgICAgIH0sCiAgICAgICIyMDI2LTEyLTIyIjogewogICAgICAgICJzdGF0dXMiOiAiT1BFTiIsCiAgICAgICAgInByZV9zdGFydCI6ICIwNDowMCIsCiAgICAgICAgInJ0aF9vcGVuIjogIjA5OjMwIiwKICAgICAgICAicnRoX2Nsb3NlIjogIjE2OjAwIiwKICAgICAgICAib3BlbmluZ19lbmQiOiAiMTA6MzAiCiAgICAgIH0sCiAgICAgICIyMDI2LTEyLTIzIjogewogICAgICAgICJzdGF0dXMiOiAiT1BFTiIsCiAgICAgICAgInByZV9zdGFydCI6ICIwNDowMCIsCiAgICAgICAgInJ0aF9vcGVuIjogIjA5OjMwIiwKICAgICAgICAicnRoX2Nsb3NlIjogIjE2OjAwIiwKICAgICAgICAib3BlbmluZ19lbmQiOiAiMTA6MzAiCiAgICAgIH0sCiAgICAgICIyMDI2LTEyLTI0IjogewogICAgICAgICJzdGF0dXMiOiAiT1BFTiIsCiAgICAgICAgInByZV9zdGFydCI6ICIwNDowMCIsCiAgICAgICAgInJ0aF9vcGVuIjogIjA5OjMwIiwKICAgICAgICAicnRoX2Nsb3NlIjogIjEzOjAwIiwKICAgICAgICAib3BlbmluZ19lbmQiOiAiMTA6MzAiCiAgICAgIH0sCiAgICAgICIyMDI2LTEyLTI1IjogewogICAgICAgICJzdGF0dXMiOiAiQ0xPU0VEIiwKICAgICAgICAicmVhc29uIjogImhvbGlkYXkiCiAgICAgIH0sCiAgICAgICIyMDI2LTEyLTI2IjogewogICAgICAgICJzdGF0dXMiOiAiQ0xPU0VEIiwKICAgICAgICAicmVhc29uIjogIndlZWtlbmQiCiAgICAgIH0sCiAgICAgICIyMDI2LTEyLTI3IjogewogICAgICAgICJzdGF0dXMiOiAiQ0xPU0VEIiwKICAgICAgICAicmVhc29uIjogIndlZWtlbmQiCiAgICAgIH0sCiAgICAgICIyMDI2LTEyLTI4IjogewogICAgICAgICJzdGF0dXMiOiAiT1BFTiIsCiAgICAgICAgInByZV9zdGFydCI6ICIwNDowMCIsCiAgICAgICAgInJ0aF9vcGVuIjogIjA5OjMwIiwKICAgICAgICAicnRoX2Nsb3NlIjogIjE2OjAwIiwKICAgICAgICAib3BlbmluZ19lbmQiOiAiMTA6MzAiCiAgICAgIH0sCiAgICAgICIyMDI2LTEyLTI5IjogewogICAgICAgICJzdGF0dXMiOiAiT1BFTiIsCiAgICAgICAgInByZV9zdGFydCI6ICIwNDowMCIsCiAgICAgICAgInJ0aF9vcGVuIjogIjA5OjMwIiwKICAgICAgICAicnRoX2Nsb3NlIjogIjE2OjAwIiwKICAgICAgICAib3BlbmluZ19lbmQiOiAiMTA6MzAiCiAgICAgIH0sCiAgICAgICIyMDI2LTEyLTMwIjogewogICAgICAgICJzdGF0dXMiOiAiT1BFTiIsCiAgICAgICAgInByZV9zdGFydCI6ICIwNDowMCIsCiAgICAgICAgInJ0aF9vcGVuIjogIjA5OjMwIiwKICAgICAgICAicnRoX2Nsb3NlIjogIjE2OjAwIiwKICAgICAgICAib3BlbmluZ19lbmQiOiAiMTA6MzAiCiAgICAgIH0sCiAgICAgICIyMDI2LTEyLTMxIjogewogICAgICAgICJzdGF0dXMiOiAiT1BFTiIsCiAgICAgICAgInByZV9zdGFydCI6ICIwNDowMCIsCiAgICAgICAgInJ0aF9vcGVuIjogIjA5OjMwIiwKICAgICAgICAicnRoX2Nsb3NlIjogIjE2OjAwIiwKICAgICAgICAib3BlbmluZ19lbmQiOiAiMTA6MzAiCiAgICAgIH0KICAgIH0KICB9LAogICJob2xpZGF5cyI6ICIyMDI2LTEyLTI1IiwKICAiaGFsZl9kYXlzIjogIjIwMjYtMTItMjQiLAogICJlYXJseV9jbG9zZSI6ICIxMzowMCIKfQo=')
$calendarData = [Text.Encoding]::UTF8.GetString($calendarBytes) | ConvertFrom-Json
$now = [DateTimeOffset]::UtcNow
$plan = $null
foreach ($day in ($calendarData.coverage.days.PSObject.Properties | Sort-Object Name)) {
    if ($day.Name -cnotmatch '^2026-12-[0-9]{2}$' -or $day.Value.status -cne 'OPEN') { continue }
    $launch = [DateTimeOffset]::ParseExact($day.Name + 'T09:55:00-05:00',
        "yyyy-MM-dd'T'HH:mm:sszzz", [Globalization.CultureInfo]::InvariantCulture)
    if ($launch -gt $now) { $plan = $launch; break }
}
if (!$plan) { throw 'PAPER_RELEASE_NO_FUTURE_DECEMBER_PLAN' }

$source = Join-Path $env:USERPROFILE 'PycharmProjectsDec2025\ibkr-trading-system'
$git = (Get-Command git.exe -CommandType Application -All | Select-Object -First 1).Source
if (!(Test-Path -LiteralPath $source -PathType Container)) { throw 'PAPER_RELEASE_CHECKOUT_PATH_INVALID' }
$knownTree = & $git -C $source rev-parse --verify --quiet "$releaseCommit^{tree}" 2>$null
if ($LASTEXITCODE -ne 0) {
    & $git -C $source fetch --quiet --no-tags origin $releaseCommit
    if ($LASTEXITCODE -ne 0) { throw 'PAPER_RELEASE_SOURCE_FETCH_FAILED' }
    $knownTree = & $git -C $source rev-parse --verify --quiet "$releaseCommit^{tree}"
    if ($LASTEXITCODE -ne 0) { throw 'PAPER_RELEASE_SOURCE_PIN_MISMATCH' }
}
if ($knownTree -cne $releaseTree) { throw 'PAPER_RELEASE_SOURCE_PIN_MISMATCH' }
$checkout = Join-Path 'C:\tmp' ('ross-paper-check-' + [guid]::NewGuid().ToString('N').Substring(0,8))
& $git -C $source -c core.longpaths=true worktree add --quiet --detach $checkout $releaseCommit
if ($LASTEXITCODE -ne 0) { throw 'PAPER_RELEASE_CHECKOUT_CREATION_FAILED' }

$calendarPath = $null
try {
    $verifiedPython = $null
    $sdkCheck = 'import sys; sys.path.insert(0,sys.argv[1]); from src.ibkr.sdk_profile import require_supported_sdk; sys.exit(0 if require_supported_sdk()==''10.50.2'' else 1)'
    foreach ($dir in (Get-ChildItem -LiteralPath 'C:\tmp' -Directory | Sort-Object Name)) {
        if ($dir.Attributes -band [IO.FileAttributes]::ReparsePoint) { continue }
        $receiptPath = Join-Path $dir.FullName 'sdk-environment.json'
        if (!(Test-Path -LiteralPath $receiptPath -PathType Leaf)) { continue }
        try { $receipt = Get-Content -LiteralPath $receiptPath -Raw | ConvertFrom-Json } catch { continue }
        $candidate = Join-Path $dir.FullName 'venv\Scripts\python.exe'
        if ($receipt.schema -cne 'IBKR_OFFICIAL_SDK_ENVIRONMENT_V1' -or
            $receipt.sdk_profile_verified -ne $true -or $receipt.sdk_version -cne '10.50.2' -or
            $receipt.python -ine $candidate -or !(Test-Path -LiteralPath $candidate -PathType Leaf)) { continue }
        try {
            $null = & $candidate -I -B -c $sdkCheck $checkout 2>$null
            if ($LASTEXITCODE -eq 0) { $verifiedPython = $candidate; break }
        } catch { continue }
    }
    if (!$verifiedPython) { throw 'PAPER_RELEASE_OFFICIAL_SDK_NOT_VERIFIED' }
    $calendarPath = Join-Path ([IO.Path]::GetTempPath()) ('ross-check-calendar-' + [guid]::NewGuid().ToString('N') + '.json')
    [IO.File]::WriteAllBytes($calendarPath, $calendarBytes)
    $plannedStart = $plan.ToString('o', [Globalization.CultureInfo]::InvariantCulture)
$rossPaperCaller = @'
Set-StrictMode -Version 2.0
$ErrorActionPreference = 'Stop'
$repo = $checkout
$python = $verifiedPython
$state = 'ENTER_EXISTING_PRIVATE_PAPER_STATE_DIRECTORY'
$calendar = $calendarPath

$volumeWitness = 'ENTER_PREPARED_PRIVATE_VOLUME_WITNESS_PATH'
$account = 'ENTER_EXPECTED_PAPER_ACCOUNT'
$offlineCheckOnly = $true

$pin = $releaseCommit
$tree = $releaseTree
$launcherShaLF = 'bb1fb1cd6fa0e76aabf2cec8a859cca69d3b23f9ecf3b1ae4d59e41be9e13b30'
$launcherShaCRLF = '74ea59cb381f7f51119da9a16f36432231a4e024538c2a0c4b376d88b4a0134c'

if ($PSVersionTable.PSEdition -ne 'Desktop' -or $PSVersionTable.PSVersion.Major -ne 5 -or
    $PSVersionTable.PSVersion.Minor -ne 1) { throw 'PAPER_RELEASE_WINDOWS_POWERSHELL_51_REQUIRED' }
if ($pin -cnotmatch '^[0-9a-f]{40}$' -or $tree -cnotmatch '^[0-9a-f]{40}$' -or
    $launcherShaLF -cnotmatch '^[0-9a-f]{64}$' -or $launcherShaCRLF -cnotmatch '^[0-9a-f]{64}$') {
    throw 'PAPER_RELEASE_ACCEPTED_SOURCE_PIN_MISSING'
}
if ($offlineCheckOnly) {
    if ($state -ceq 'ENTER_EXISTING_PRIVATE_PAPER_STATE_DIRECTORY') { $state = '' }
    if ($calendar -ceq 'ENTER_REVIEWED_CALENDAR_JSON_PATH') { $calendar = '' }
    if ($calendarSha -ceq 'ENTER_REVIEWED_CALENDAR_JSON_SHA256') { $calendarSha = '' }
    if ($volumeWitness -ceq 'ENTER_PREPARED_PRIVATE_VOLUME_WITNESS_PATH') { $volumeWitness = '' }
    if ($account -ceq 'ENTER_EXPECTED_PAPER_ACCOUNT') { $account = '' }
    if ($plannedStart -ceq 'ENTER_PLANNED_START_ISO8601') { $plannedStart = '' }
}
if ((!$offlineCheckOnly -or $account) -and $account -cnotmatch '^DUK?[0-9]+$') { throw 'PAPER_RELEASE_EXPECTED_ACCOUNT_REQUIRED' }
if ((!$offlineCheckOnly -or $calendarSha) -and $calendarSha -cnotmatch '^[0-9a-f]{64}$') { throw 'PAPER_RELEASE_CALENDAR_HASH_REQUIRED' }

function Local-Path([string]$Path, [string]$Type, [string]$Gate) {
    if ($Path -notmatch '^[A-Za-z]:\\' -or !(Test-Path -LiteralPath $Path -PathType $Type)) { throw $Gate }
    $item = Get-Item -LiteralPath $Path -Force
    $full = $item.FullName
    $drive = New-Object IO.DriveInfo -ArgumentList ([IO.Path]::GetPathRoot($full))
    if ($drive.DriveType -ne [IO.DriveType]::Fixed) { throw $Gate }
    while ($null -ne $item) {
        if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw $Gate }
        $parent = Split-Path -Parent $item.FullName
        if (!$parent -or $parent -eq $item.FullName) { break }
        $item = Get-Item -LiteralPath $parent -Force
    }
    return $full
}

$repo = Local-Path $repo Container 'PAPER_RELEASE_CHECKOUT_PATH_INVALID'
$python = Local-Path $python Leaf 'PAPER_RELEASE_PYTHON_PATH_INVALID'
if (!$offlineCheckOnly -or $state) { $state = Local-Path $state Container 'PAPER_RELEASE_EXISTING_PRIVATE_STATE_REQUIRED' }
if (!$offlineCheckOnly -or $calendar) { $calendar = Local-Path $calendar Leaf 'PAPER_RELEASE_REVIEWED_CALENDAR_REQUIRED' }
if ($state -and ($state -eq $repo -or $state.StartsWith($repo.TrimEnd('\') + '\', [StringComparison]::OrdinalIgnoreCase))) {
    throw 'PAPER_RELEASE_PRIVATE_STATE_MUST_BE_OUTSIDE_CHECKOUT'
}
if ($offlineCheckOnly) {
    if ($state) {
        foreach ($name in @('ibkr_system.db','order-id.json','submission-guard.json','entry-fee-ceiling.json','volume-witness.json')) {
            $artifact = Join-Path $state $name
            if (Get-Item -LiteralPath $artifact -Force -ErrorAction SilentlyContinue) {
                $null = Local-Path $artifact Leaf 'PAPER_RELEASE_PRIVATE_INPUT_PATH_INVALID'
            }
        }
    }
    if ($volumeWitness) { $volumeWitness = Local-Path $volumeWitness Leaf 'PAPER_RELEASE_VOLUME_CALIBRATION_REQUIRED' }
} else {
    $null = Local-Path (Join-Path $state 'ibkr_system.db') Leaf 'PAPER_RELEASE_EXISTING_STATE_DATABASE_REQUIRED'
    foreach ($name in @('order-id.json','submission-guard.json')) {
        $artifact = Join-Path $state $name
        $null = Local-Path $artifact Leaf 'PAPER_RELEASE_EXISTING_STATE_FILES_REQUIRED'
    }
    $volumeWitness = Local-Path $volumeWitness Leaf 'PAPER_RELEASE_VOLUME_CALIBRATION_REQUIRED'
    $null = Local-Path (Join-Path $state 'entry-fee-ceiling.json') Leaf 'PAPER_RELEASE_ENTRY_COST_AUTHORITY_REQUIRED'
}
if (@(Get-ChildItem Env: | Where-Object { $_.Name -like 'GIT_*' }).Count) {
    throw 'PAPER_RELEASE_INHERITED_GIT_CONFIGURATION'
}
$git = (Get-Command git.exe -CommandType Application -All -ErrorAction Stop | Select-Object -First 1).Source
function Checked-Git([string[]]$Arguments) {
    $result = @(& $git --no-optional-locks -C $repo @Arguments 2>$null)
    if ($LASTEXITCODE -ne 0) { throw 'PAPER_RELEASE_GIT_VERIFICATION_FAILED' }
    return $result
}
$actualRoot = @(Checked-Git @('rev-parse','--show-toplevel'))
if ($actualRoot.Count -ne 1 -or ($actualRoot[0].Replace('/','\')) -ine $repo) {
    throw 'PAPER_RELEASE_CHECKOUT_ROOT_MISMATCH'
}
if ((Checked-Git @('rev-parse','HEAD')) -cne $pin -or
    (Checked-Git @('rev-parse','HEAD^{tree}')) -cne $tree) {
    throw 'PAPER_RELEASE_ACCEPTED_CHECKOUT_REQUIRED'
}
$files = @(Checked-Git @('ls-files','-v'))
if (@($files | Where-Object { $_ -cnotmatch '^H ' }).Count -or
    @(Checked-Git @('-c','core.fsmonitor=false','status','--porcelain=v1','--untracked-files=all')).Count) {
    throw 'PAPER_RELEASE_CLEAN_CHECKOUT_REQUIRED'
}
function Get-Sha256Hex([string]$Path) {
    $sha256 = [Security.Cryptography.SHA256]::Create()
    try {
        $stream = [IO.File]::OpenRead($Path)
        try {
            return [BitConverter]::ToString($sha256.ComputeHash($stream)).Replace('-', '').ToLowerInvariant()
        } finally {
            $stream.Dispose()
        }
    } finally {
        $sha256.Dispose()
    }
}

$launcher = Local-Path (Join-Path $repo 'scripts\certification\ross_paper_release_operator.py') Leaf 'PAPER_RELEASE_OPERATOR_SOURCE_MISSING'
if ((Get-Sha256Hex $launcher) -cnotin @($launcherShaLF, $launcherShaCRLF)) {
    throw 'PAPER_RELEASE_OPERATOR_SOURCE_HASH_MISMATCH'
}
if (!$offlineCheckOnly -and (Get-Sha256Hex $calendar) -cne $calendarSha) {
    throw 'PAPER_RELEASE_CALENDAR_HASH_MISMATCH'
}

if ($offlineCheckOnly) {
    $checkArguments = @('-I','-B',$launcher,'--check-only')
    if ($state) { $checkArguments += @('--state',$state) }
    if ($calendar) { $checkArguments += @('--calendar',$calendar) }
    if ($calendarSha) { $checkArguments += @('--calendar-sha256',$calendarSha) }
    if ($volumeWitness) { $checkArguments += @('--witness',$volumeWitness) }
    if ($plannedStart) { $checkArguments += @("--planned-start=$plannedStart") }
    $previousAccount = [Environment]::GetEnvironmentVariable('ROSS_PAPER_EXPECTED_ACCOUNT', 'Process')
    try {
        [Environment]::SetEnvironmentVariable('ROSS_PAPER_EXPECTED_ACCOUNT', $account, 'Process')
        $checkOutput = @(& $python @checkArguments 2>$null)
        $checkExit = $LASTEXITCODE
    } finally {
        [Environment]::SetEnvironmentVariable('ROSS_PAPER_EXPECTED_ACCOUNT', $previousAccount, 'Process')
    }
    if ($checkOutput.Count -ne 1 -or $checkExit -notin @(0,2)) { throw 'PAPER_RELEASE_INVALID_OFFLINE_RECEIPT' }
    try {
        $report = $checkOutput[0] | ConvertFrom-Json -ErrorAction Stop
        if ($report.paper_ready -isnot [bool] -or $report.paper_ready -or $report.native_acceptance -cne 'PENDING' -or
            $report.status -cnotmatch '^PAPER_RELEASE_OFFLINE_PREFLIGHT_(COMPLETE|BLOCKED|UNAVAILABLE|ARGUMENTS_INVALID)$' -or
            ($checkExit -eq 0) -ne ($report.status -ceq 'PAPER_RELEASE_OFFLINE_PREFLIGHT_COMPLETE')) {
            throw 'PAPER_RELEASE_INVALID_OFFLINE_RECEIPT'
        }
    } catch {
        throw 'PAPER_RELEASE_INVALID_OFFLINE_RECEIPT'
    }
    Write-Output $checkOutput[0]
    return
}

'@
$rossPaperTokens = $null
$rossPaperParseErrors = $null
$rossPaperAst = [System.Management.Automation.Language.Parser]::ParseInput(
    $rossPaperCaller, [ref]$rossPaperTokens, [ref]$rossPaperParseErrors)
if ($rossPaperParseErrors.Count -ne 0) { throw 'PAPER_RELEASE_NATIVE_POWERSHELL_PARSE_FAILED' }
& ($rossPaperAst.GetScriptBlock())

} finally {
    if ($calendarPath -and (Test-Path -LiteralPath $calendarPath -PathType Leaf)) {
        Remove-Item -LiteralPath $calendarPath
    }
    & $git -C $source worktree remove $checkout
    if ($LASTEXITCODE -ne 0) { Write-Warning 'PAPER_RELEASE_TEMP_CHECKOUT_CLEANUP_NEEDED' }
}
}
