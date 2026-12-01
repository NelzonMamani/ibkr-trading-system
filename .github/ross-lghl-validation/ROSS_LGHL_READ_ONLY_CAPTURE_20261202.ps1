& {
$ErrorActionPreference = 'Stop'
$now = [DateTimeOffset](Get-Date).ToUniversalTime()
$start = [DateTimeOffset]'2026-12-02T14:40:00+00:00'
$cutoff = [DateTimeOffset]'2026-12-02T14:50:00+00:00'
if ($now -lt $start -or $now -ge $cutoff) { throw 'ROSS_CAPTURE_OUTSIDE_APPROVED_WINDOW' }
if ($PSVersionTable.PSEdition -ne 'Desktop' -or $PSVersionTable.PSVersion.Major -ne 5 -or
    $PSVersionTable.PSVersion.Minor -ne 1) { throw 'WINDOWS_POWERSHELL_51_REQUIRED' }
$pin = '073940befaf8f4bd11c5b7006dde53f7d8884972'
if ($pin -cnotmatch '^[0-9a-f]{40}$') { throw 'ROSS_RELEASE_PIN_REQUIRED' }
$tree = 'b90ff9b68afcbc5eb519964cd2a9e2cbe40879f3'
$existing = Join-Path $env:USERPROFILE 'PycharmProjectsDec2025\ibkr-trading-system'
if (@(Get-ChildItem Env: | Where-Object { $_.Name -like 'GIT_*' }).Count) {
    throw 'ROSS_INHERITED_GIT_CONFIGURATION'
}
$git = (Get-Command git.exe -CommandType Application -All | Select-Object -First 1).Source
& $git -C $existing fetch --quiet origin $pin
if ($LASTEXITCODE -ne 0) { throw 'ROSS_SOURCE_FETCH_FAILED' }
if ((& $git -C $existing rev-parse FETCH_HEAD) -cne $pin -or
    (& $git -C $existing rev-parse "$pin^{tree}") -cne $tree) { throw 'ROSS_SOURCE_PIN_MISMATCH' }
$checkout = Join-Path 'C:\tmp' ('ross-p01-' + [Guid]::NewGuid().ToString('N').Substring(0,8))
& $git -C $existing -c core.longpaths=true worktree add --quiet --detach $checkout $pin
if ($LASTEXITCODE -ne 0 -or (& $git -C $checkout rev-parse HEAD) -cne $pin -or
    (& $git -C $checkout rev-parse 'HEAD^{tree}') -cne $tree) {
    throw 'ROSS_WORKTREE_VERIFICATION_FAILED'
}
$dirty = @(& $git -C $checkout status --porcelain=v1 --untracked-files=all)
if ($LASTEXITCODE -ne 0 -or $dirty.Count) { throw 'ROSS_CLEAN_WORKTREE_REQUIRED' }
$verifySdk = 'import sys; from importlib.metadata import version; sys.path.insert(0,sys.argv[1]); from src.ibkr.sdk_profile import require_supported_sdk; sys.exit(0 if require_supported_sdk()==''10.50.2'' and version(''protobuf'')==''5.29.5'' else 1)'
$verifiedPython = $null
foreach ($root in (Get-ChildItem -LiteralPath 'C:\tmp' -Directory | Sort-Object Name)) {
    if ($root.Attributes -band [IO.FileAttributes]::ReparsePoint) { continue }
    $receiptPath = Join-Path $root.FullName 'sdk-environment.json'
    if (!(Test-Path -LiteralPath $receiptPath -PathType Leaf)) { continue }
    try { $receipt = Get-Content -LiteralPath $receiptPath -Raw | ConvertFrom-Json } catch { continue }
    $candidate = Join-Path $root.FullName 'venv\Scripts\python.exe'
    if ($receipt.schema -cne 'IBKR_OFFICIAL_SDK_ENVIRONMENT_V1' -or
        $receipt.sdk_profile_verified -ne $true -or $receipt.sdk_version -cne '10.50.2' -or
        $receipt.python -ine $candidate -or !(Test-Path -LiteralPath $candidate -PathType Leaf)) { continue }
    try {
        $null = & $candidate -I -B -c $verifySdk $checkout 2>$null
        if ($LASTEXITCODE -eq 0) { $verifiedPython = $candidate; break }
    } catch { continue }
}
if (!$verifiedPython) { throw 'ROSS_OFFICIAL_SDK_NOT_VERIFIED' }

$runner = Join-Path $checkout 'scripts\certification\capture_tws_volume_display.ps1'
$tokens = $null
$errors = $null
$null = [System.Management.Automation.Language.Parser]::ParseFile($runner, [ref]$tokens, [ref]$errors)
if ($errors.Count) { throw 'ROSS_CAPTURE_PARSER_FAILURE' }
if ($env:ROSS_LGHL_VALIDATE_ONLY -ceq '1') {
    Write-Output 'ROSS_LGHL_POWERSHELL_51_VALIDATED_NO_BROKER'
    return
}
Write-Host 'Bring the existing LGHL TWS watchlist with full Volume visible to the foreground.'
Start-Sleep -Seconds 8
if ([DateTimeOffset](Get-Date).ToUniversalTime() -ge $cutoff) { throw 'ROSS_CAPTURE_OUTSIDE_APPROVED_WINDOW' }
& $runner -ExpectedCommit $pin -ExpectedTree $tree -VolumeSymbol LGHL -PythonExecutable $verifiedPython
}
