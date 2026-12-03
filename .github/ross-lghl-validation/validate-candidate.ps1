param([Parameter(Mandatory=$true)][string]$LauncherPath)

$ErrorActionPreference = 'Stop'
if ($PSVersionTable.PSVersion.Major -ne 5 -or $PSVersionTable.PSVersion.Minor -ne 1 -or
    $PSVersionTable.PSEdition -cne 'Desktop') { throw 'EXPECTED_NATIVE_POWERSHELL_51' }
$release = $env:ROSS_LGHL_RELEASE_COMMIT
if ($release -cnotmatch '^[0-9a-f]{40}$') { throw 'ROSS_RELEASE_PIN_REQUIRED' }
$source = Join-Path $env:USERPROFILE 'PycharmProjectsDec2025\ibkr-trading-system'
$checkout = Join-Path 'C:\tmp' ('ross-p01-' + $release.Substring(0,12))
if (Test-Path -LiteralPath $checkout) { throw 'VALIDATION_WORKTREE_ALREADY_PRESENT' }
$sourceHead = & git -C $source rev-parse --verify HEAD
if ($LASTEXITCODE -ne 0 -or $sourceHead -cne $release) { throw 'VALIDATION_SOURCE_PIN_MISMATCH' }

$tokens = $null; $errors = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile($LauncherPath, [ref]$tokens, [ref]$errors)
if ($errors.Count) { throw ($errors | Out-String) }
if ($ast.EndBlock.Statements.Count -ne 1) { throw 'EXPECTED_ONE_PASTE_BLOCK' }
$block = $ast.GetScriptBlock()
$previousFlag = [Environment]::GetEnvironmentVariable('ROSS_LGHL_VALIDATE_ONLY', 'Process')
$env:ROSS_LGHL_VALIDATE_ONLY = '1'
try {
    foreach ($invalid in @('', 'aapl', 'AAPL ', "AAPL`n", 'AAPL;exit')) {
        $refused = $false
        try { & $block -VolumeSymbol $invalid 6>$null | Out-Null }
        catch {
            if ($_.Exception.Message -cne 'ROSS_EXACT_VOLUME_SYMBOL_REQUIRED') { throw }
            $refused = $true
        }
        if (!$refused -or (Test-Path -LiteralPath $checkout)) { throw 'INVALID_SYMBOL_NOT_REFUSED_BEFORE_PREPARATION' }
    }
    $attempt = 0
    foreach ($symbol in 'LGHL','BRK B') {
        $attempt++
        $result = @(& $block -VolumeSymbol $symbol 6>$null)
        if ($result.Count -ne 1 -or $result[0] -cne 'ROSS_LGHL_POWERSHELL_51_VALIDATED_NO_BROKER') {
            throw 'CAPTURE_VALIDATION_RECEIPT_MISSING'
        }
        $actual = & git -C $checkout rev-parse --verify HEAD
        if ($LASTEXITCODE -ne 0 -or $actual -cne $release) { throw 'VALIDATION_WORKTREE_PIN_MISMATCH' }
        $currentSourceHead = & git -C $source rev-parse --verify HEAD
        if ($LASTEXITCODE -ne 0 -or $currentSourceHead -cne $sourceHead) { throw 'VALIDATION_SOURCE_HEAD_CHANGED' }
        Write-Host ('WINDOW_CHECK_VALIDATION_PASS_' + $attempt + ': ' + $result[0])
    }
    $hash = (Get-FileHash -LiteralPath $LauncherPath -Algorithm SHA256).Hash.ToLowerInvariant()
    Write-Host ('WINDOW_CHECK_VALIDATED_SHA256=' + $hash)
} finally {
    [Environment]::SetEnvironmentVariable('ROSS_LGHL_VALIDATE_ONLY', $previousFlag, 'Process')
}
