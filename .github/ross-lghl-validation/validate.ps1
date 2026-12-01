$ErrorActionPreference = 'Stop'
if ($PSVersionTable.PSVersion.Major -ne 5 -or $PSVersionTable.PSVersion.Minor -ne 1 -or
    $PSVersionTable.PSEdition -cne 'Desktop') { throw 'EXPECTED_NATIVE_POWERSHELL_51' }
$path = Join-Path $PSScriptRoot 'ROSS_LGHL_READ_ONLY_CAPTURE_20261202.ps1'
$tokens = $null; $errors = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile($path, [ref]$tokens, [ref]$errors)
if ($errors.Count) { throw ($errors | Out-String) }
if ($ast.EndBlock.Statements.Count -ne 1) { throw 'EXPECTED_ONE_PASTE_BLOCK' }
$block = $ast.GetScriptBlock()
$env:ROSS_LGHL_VALIDATE_ONLY = '1'
try {
    function Get-Date { [datetime]'2026-12-02T14:50:00Z' }
    $refused = $false
    try { & $block } catch {
        if ($_.Exception.Message -cne 'ROSS_CAPTURE_OUTSIDE_APPROVED_WINDOW') { throw }
        $refused = $true
    }
    if (!$refused) { throw 'CAPTURE_CUTOFF_NOT_ENFORCED' }

    function Get-Date { [datetime]'2026-12-02T14:40:00Z' }
    $result = @(& $block 6>$null)
    if ($result.Count -ne 1 -or $result[0] -cne 'ROSS_LGHL_POWERSHELL_51_VALIDATED_NO_BROKER') {
        throw 'CAPTURE_VALIDATION_RECEIPT_MISSING'
    }
    Write-Host $result[0]
    Get-FileHash -LiteralPath $path -Algorithm SHA256
} finally {
    Remove-Item Env:ROSS_LGHL_VALIDATE_ONLY
}
