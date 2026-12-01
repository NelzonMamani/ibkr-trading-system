[CmdletBinding()]
param([Parameter(Mandatory=$true)][ValidatePattern('^[0-9a-f]{40}$')][string]$ExpectedCommit,
      [ValidateSet('quotes','final-orders','live-volume','live-volume-stream')][string]$DiagnosticProfile = 'quotes',
      [ValidatePattern('^[0-9a-f]{40}$')][string]$ExpectedTree,
      [ValidatePattern('^[A-Z][A-Z0-9. -]{0,14}$')][string]$VolumeSymbol,
      [string]$PythonExecutable)
if ($DiagnosticProfile -ne 'quotes' -and !$ExpectedTree) { throw 'This profile requires the reviewed tree.' }
if ($DiagnosticProfile -ne 'live-volume' -and $VolumeSymbol) {
    throw 'An exact US stock symbol applies only to the live-volume profile.'
}
& {
    $ErrorActionPreference = 'Stop'
    $pin = $ExpectedCommit
    $source = 'C:\Users\nelzo\PycharmProjectsDec2025\ibkr-trading-system'
    $python = 'C:\tmp\pr1091-cert-env-20260923\Scripts\python.exe'
    if ($PythonExecutable) { $python = $PythonExecutable }
    $base = 'C:\tmp'
    if ($PSVersionTable.PSEdition -ne 'Desktop' -or $PSVersionTable.PSVersion.Major -ne 5) {
        throw 'Use Windows PowerShell5.1.'
    }
    if (!(Test-Path $python -PathType Leaf) -or !(Test-Path $base -PathType Container)) {
        throw 'Verified Python/base directory missing.'
    }
    # Interpreter/platform checks run inside the supervised120s child.
    $publishedRef = if ($DiagnosticProfile -ne 'quotes') { $pin } else { 'codex/quote-transport-diagnostic' }
    & git -C $source fetch origin $publishedRef
    if ($global:LASTEXITCODE -ne 0) { throw 'Fetch failed.' }
    $published = (& git -C $source rev-parse FETCH_HEAD | Out-String).Trim()
    if ($global:LASTEXITCODE -ne 0 -or $published -cne $pin) { throw 'Published head differs from reviewed pin.' }
    $tree = (& git -C $source rev-parse ($pin + '^{tree}') | Out-String).Trim()
    if ($global:LASTEXITCODE -ne 0) { throw 'Reviewed tree unavailable.' }
    if ($DiagnosticProfile -ne 'quotes' -and $tree -cne $ExpectedTree) { throw 'Reviewed tree differs.' }
    $entries = @(& git -C $source ls-tree -r -l $pin)
    if ($global:LASTEXITCODE -ne 0) { throw 'Cannot estimate checkout size.' }
    [long]$bytes = 0
    foreach ($line in $entries) {
        if ($line -match '^\d+ blob [0-9a-f]+\s+(\d+)\t') { $bytes += [long]$Matches[1] }
    }
    $drive = New-Object IO.DriveInfo([IO.Path]::GetPathRoot($base))
    if ($drive.AvailableFreeSpace -lt [Math]::Max(536870912, $bytes * 1.25 + 268435456)) {
        throw 'Insufficient free space; nothing deleted.'
    }
    $root = Join-Path $base ('qtransport-' + [guid]::NewGuid().ToString('N').Substring(0,8))
    New-Item -ItemType Directory -Path $root | Out-Null
    $checkout = Join-Path $root 's'
    & git -C $source -c core.longpaths=true worktree add --detach $checkout $pin
    if ($global:LASTEXITCODE -ne 0) { throw "Preparation failed; retain $root." }
    $actual = (& git -C $checkout rev-parse HEAD | Out-String).Trim()
    if ($global:LASTEXITCODE -ne 0 -or $actual -cne $pin) { throw 'Checkout commit mismatch.' }
    $actualTree = (& git -C $checkout rev-parse 'HEAD^{tree}' | Out-String).Trim()
    if ($global:LASTEXITCODE -ne 0 -or $actualTree -cne $tree) { throw 'Checkout tree mismatch.' }
    $evidence = Join-Path $root 'e'
    New-Item -ItemType Directory -Path $evidence | Out-Null
    $payload = Join-Path $checkout 'scripts\certification\quote_transport_diagnostic.py'
    . (Join-Path $checkout 'scripts\certification\Invoke-ReadonlyObservation.ps1')
    Write-Host "$DiagnosticProfile diagnostic only. Fresh root: $root"
    $sessionScope = if ($DiagnosticProfile -eq 'live-volume') { 'Actual PRE or RTH' } else { 'Normal RTH' }
    Write-Host "$sessionScope and PAPER TWS Read-Only API127.0.0.1:7497; unused client71 required."
    Write-Host "Cooperative stop: New-Item -ItemType File -Force '$evidence\STOP_REQUESTED'"
    $profileArgs = @()
    if ($DiagnosticProfile -ne 'quotes') { $profileArgs = @($DiagnosticProfile,$ExpectedTree) }
    if ($DiagnosticProfile -eq 'live-volume' -and $VolumeSymbol) { $profileArgs += @($VolumeSymbol) }
    $scope = switch ($DiagnosticProfile) {
        'final-orders' { 'FINAL_ORDERS_DIAGNOSTIC_ONLY' }
        'live-volume'  { 'LIVE_VOLUME_DIAGNOSTIC_ONLY' }
        'live-volume-stream' { 'LIVE_VOLUME_STREAM_DIAGNOSTIC_ONLY' }
        default        { 'QUOTE_DIAGNOSTIC_ONLY' }
    }
    $probe = Invoke-ObservationChild -Python $python `
        -ChildArguments (@('-E','-u',$payload,'probe',$root,$pin) + $profileArgs) `
        -LogPrefix (Join-Path $evidence 'probe-process') `
        -StopPath (Join-Path $evidence 'STOP_REQUESTED') -BudgetSeconds 120 -StopSeconds 30
    # A live/unproven child causes Invoke-ObservationChild to throw: no packaging.
    if (!$probe.Exited) { throw 'Probe exit unverified; retain local evidence.' }
    $exitCode = if ($probe.TimedOut) { 124 } else { $probe.ExitCode }
    @{ probe_exit=$probe.ExitCode; probe_timed_out=$probe.TimedOut; final_exit=$exitCode;
       scope=$scope; PAPER_READY=$false; PAPER_READINESS_GATE='FAIL' } |
        ConvertTo-Json | Set-Content -Encoding UTF8 (Join-Path $evidence 'outer-status.json')
    if ($DiagnosticProfile -eq 'live-volume-stream') {
        if ($probe.TimedOut) { throw 'The SPY stream diagnostic timed out. Preserve local evidence.' }
        $privacy = Get-Content -LiteralPath (Join-Path $evidence 'privacy-probe.json') -Raw | ConvertFrom-Json
        $summaryFile = Get-Item -LiteralPath (Join-Path $evidence 'stream-volume-summary.json')
        if ($privacy.passed -isnot [bool] -or !$privacy.passed -or $summaryFile.Length -gt 8192) {
            throw 'The bounded stream summary could not be verified. Preserve local evidence.'
        }
        $summary = Get-Content -LiteralPath $summaryFile.FullName -Raw | ConvertFrom-Json
        if ($summary.probe -cne 'SPY_LIVE_READ_ONLY_STREAM' -or
            $summary.PAPER_READY -isnot [bool] -or $summary.PAPER_READY) {
            throw 'The bounded stream summary differs from the requested scope.'
        }
        $summary | Add-Member -NotePropertyName exit_code -NotePropertyValue $exitCode
        $summaryFields = @('probe','symbol','status','sdk','stream_volume_status','requested_type','returned_type',
            'request_verified','coverage_verified','tick8_path_verified','volume_counts','callback_counts','volume_value_usable',
            'broker_error_codes','local_cancel_and_retirement_verified','broker_audit_completed','disconnected',
            'zero_order_mutations','PAPER_READY','exit_code')
        $summary | Select-Object -Property $summaryFields | ConvertTo-Json -Depth 6 -Compress
        if ($exitCode -notin @(0,2)) { throw 'The SPY stream diagnostic failed. Preserve local evidence.' }
        return
    }
    if ($DiagnosticProfile -eq 'live-volume') {
        Write-Host "Probe effective exit: $exitCode. PAPER_READY=NO."
        Write-Host "Private native volume probe: $root\volume-probe.json. Keep this root on the laptop."
        if ($exitCode -ne 0) { throw "Volume diagnostic exit $exitCode. Inspect local result.json and outer-status.json." }
        try {
            $privateProbe = Get-Content -LiteralPath (Join-Path $root 'volume-probe.json') -Raw | ConvertFrom-Json
            $selectedVolumeSymbol = [string]$privateProbe.watchlist.symbol
        } catch { throw 'Private volume probe symbol unavailable.' }
        if ($selectedVolumeSymbol -cnotmatch '^[A-Z][A-Z0-9. -]{0,14}\z') {
            throw 'Private volume probe symbol invalid.'
        }
        Write-Host $selectedVolumeSymbol
        return
    }
    $packagePrefix = Join-Path $root 'package-process'
    $package = Invoke-ObservationChild -Python $python `
        -ChildArguments (@('-E','-u',$payload,'package',$root,$pin) + $profileArgs) `
        -LogPrefix $packagePrefix -StopPath (Join-Path $evidence 'PACKAGE_STOP_REQUESTED') `
        -BudgetSeconds 90 -StopSeconds 30
    if (!$package.Exited -or $package.TimedOut -or $package.ExitCode -ne 0) {
        throw "Packaging/ privacy verification failed; retain $root. No ZIP announced."
    }
    foreach ($suffix in @('.stdout.log','.stderr.log','.process.json')) {
        Copy-Item -LiteralPath ($packagePrefix + $suffix) -Destination $evidence
    }
    $sealed = Invoke-ObservationChild -Python $python `
        -ChildArguments (@('-E','-u',$payload,'seal',$root,$pin) + $profileArgs) `
        -LogPrefix (Join-Path $root 'seal-process') `
        -StopPath (Join-Path $evidence 'PACKAGE_STOP_REQUESTED') -BudgetSeconds 90 -StopSeconds 30
    $zipName = switch ($DiagnosticProfile) {
        'final-orders' { 'final-orders-diagnostic-upload.zip' }
        default        { 'quote-diagnostic-upload.zip' }
    }
    $zip = Join-Path $root $zipName
    if (!$sealed.Exited -or $sealed.TimedOut -or $sealed.ExitCode -ne 0 -or !(Test-Path $zip -PathType Leaf)) {
        throw "Privacy sealing failed; retain $root. No ZIP announced."
    }
    Write-Host "PRIVACY-VERIFIED DIAGNOSTIC ZIP: $zip"
    Write-Host "Probe effective exit: $exitCode. Inspect result.json and outer-status.json separately."
    Write-Host 'Exit0 means this bounded diagnostic completed; it is not natural Ross acceptance.'
    Write-Host "Retained root: $root; PAPER_READY=NO. Do not retry automatically."
    if ($exitCode -ne 0) { throw "Diagnostic nonzero exit $exitCode; preserve the archive and all local evidence." }
}
