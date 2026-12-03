[CmdletBinding()]
param([string]$VolumeSymbol)

& {
$ErrorActionPreference = 'Stop'
if ($PSVersionTable.PSEdition -ne 'Desktop' -or $PSVersionTable.PSVersion.Major -ne 5 -or
    $PSVersionTable.PSVersion.Minor -ne 1) { throw 'WINDOWS_POWERSHELL_51_REQUIRED' }
if ($VolumeSymbol -cnotmatch '\A[A-Z][A-Z0-9. -]{0,14}\z' -or
    $VolumeSymbol -cne $VolumeSymbol.Trim()) { throw 'ROSS_EXACT_VOLUME_SYMBOL_REQUIRED' }
$pin = '29c78f77c3ce4bfa9e264c6b8fe0bf97e836ca2f'
$tree = 'a44f4ef8f87b7855174f172b6be32279604e3fdf'
if ($pin -cnotmatch '^[0-9a-f]{40}$' -or $tree -cnotmatch '^[0-9a-f]{40}$') {
    throw 'ROSS_RELEASE_PIN_REQUIRED'
}
$project = Join-Path $env:USERPROFILE 'PycharmProjectsDec2025\ibkr-trading-system'
$base = 'C:\tmp'
$checkout = Join-Path $base ('ross-p01-' + $pin.Substring(0,12))
if (@(Get-ChildItem Env: | Where-Object { $_.Name -like 'GIT_*' }).Count) {
    throw 'ROSS_INHERITED_GIT_CONFIGURATION'
}
if (!(Test-Path -LiteralPath $project -PathType Container) -or
    !(Test-Path -LiteralPath $base -PathType Container)) { throw 'ROSS_PROJECT_OR_TEMP_MISSING' }
$git = (Get-Command git.exe -CommandType Application -All | Select-Object -First 1).Source
$projectRoot = & $git -C $project rev-parse --show-toplevel
if ($LASTEXITCODE -ne 0 -or $projectRoot -ine $project.Replace('\','/')) {
    throw 'ROSS_PROJECT_VERIFICATION_FAILED'
}
if (!(Test-Path -LiteralPath $checkout)) {
    $localCommit = & $git -C $project rev-parse --verify --quiet "$pin^{commit}"
    if ($LASTEXITCODE -ne 0 -or $localCommit -cne $pin) {
        & $git -C $project fetch --quiet --no-tags --no-write-fetch-head origin $pin
        if ($LASTEXITCODE -ne 0) { throw 'ROSS_RELEASE_FETCH_FAILED' }
    }
    $fetchCommit = & $git -C $project rev-parse --verify "$pin^{commit}"
    if ($LASTEXITCODE -ne 0 -or $fetchCommit -cne $pin) { throw 'ROSS_RELEASE_COMMIT_MISMATCH' }
    $fetchTree = & $git -C $project rev-parse --verify "$pin^{tree}"
    if ($LASTEXITCODE -ne 0 -or $fetchTree -cne $tree) { throw 'ROSS_RELEASE_TREE_MISMATCH' }
    & $git -C $project -c core.longpaths=true worktree add --quiet --detach $checkout $pin
    if ($LASTEXITCODE -ne 0) { throw 'ROSS_WORKTREE_CREATE_FAILED' }
}
if (!(Test-Path -LiteralPath $checkout -PathType Container) -or
    (Get-Item -LiteralPath $checkout).Attributes -band [IO.FileAttributes]::ReparsePoint) {
    throw 'ROSS_WORKTREE_VERIFICATION_FAILED'
}
$registered = @(& $git -C $project worktree list --porcelain)
if ($LASTEXITCODE -ne 0 -or ('worktree ' + $checkout.Replace('\','/')) -notin $registered) {
    throw 'ROSS_WORKTREE_VERIFICATION_FAILED'
}
$checkoutCommit = & $git -C $checkout rev-parse --verify HEAD
if ($LASTEXITCODE -ne 0 -or $checkoutCommit -cne $pin) { throw 'ROSS_WORKTREE_VERIFICATION_FAILED' }
$checkoutTree = & $git -C $checkout rev-parse --verify 'HEAD^{tree}'
if ($LASTEXITCODE -ne 0 -or $checkoutTree -cne $tree) { throw 'ROSS_WORKTREE_VERIFICATION_FAILED' }
$null = & $git -C $checkout symbolic-ref --quiet HEAD
if ($LASTEXITCODE -ne 1) { throw 'ROSS_DETACHED_WORKTREE_REQUIRED' }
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
# The exact recorder remains in its own PowerShell process. This copy of its
# native helper adds only the privacy-safe overlap description for preflight.
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
$helperPath = Join-Path $checkout 'scripts\certification\TwsVolumeDisplayCapture.cs'
$source = [IO.File]::ReadAllText($helperPath)
$declaration = 'public static class Native {'
if ($source.IndexOf($declaration) -lt 0 -or $source.IndexOf($declaration) -ne $source.LastIndexOf($declaration)) {
    throw 'ROSS_TWS_NATIVE_HELPER_UNEXPECTED'
}
$describe = @'
        public static string DescribeFirstOverlap(IntPtr owner, Rectangle region) {
            var seen = new System.Collections.Generic.HashSet<IntPtr>();
            IntPtr above = GetWindow(owner, 3);
            while (above != IntPtr.Zero) {
                if (seen.Count >= 4096 || !seen.Add(above)) return "Z_ORDER_UNAVAILABLE";
                int cloaked = 0;
                bool hiddenByDwm = DwmGetWindowAttribute(above, 14, out cloaked, sizeof(int)) == 0 && cloaked != 0;
                if (IsWindowVisible(above) && !IsIconic(above) && !hiddenByDwm) {
                    RECT raw;
                    if (!GetWindowRect(above, out raw)) return "WINDOW_BOUNDS_UNAVAILABLE";
                    Rectangle overlap = Rectangle.Intersect(raw.Rectangle, region);
                    if (overlap.Width > 0 && overlap.Height > 0) {
                        var windowClass = new StringBuilder(128);
                        GetClassName(above, windowClass, windowClass.Capacity);
                        string kind = windowClass.ToString();
                        string process = "UNKNOWN";
                        uint pid = WindowProcessId(above);
                        try {
                            using (Process app = Process.GetProcessById(checked((int)pid))) {
                                if (System.Text.RegularExpressions.Regex.IsMatch(app.ProcessName, @"\A[A-Za-z0-9_.-]{1,48}\z"))
                                    process = app.ProcessName;
                            }
                        } catch (ArgumentException) { }
                          catch (InvalidOperationException) { }
                          catch (System.ComponentModel.Win32Exception) { }
                        string category = kind == "Shell_TrayWnd" || kind == "Shell_SecondaryTrayWnd" ? "WINDOWS_TASKBAR" :
                            pid == WindowProcessId(owner) ? "TWS_OVERLAY" : "OTHER_WINDOW";
                        return category + ":" + process + ":" + overlap.Width + "x" + overlap.Height;
                    }
                }
                above = GetWindow(above, 3);
            }
            return "OVERLAP_CLEARED_BEFORE_DESCRIPTION";
        }
'@
Add-Type -TypeDefinition $source.Replace($declaration, "$declaration`n$describe") -ReferencedAssemblies @(
    'System.dll', 'System.Core.dll', 'System.Drawing.dll', 'System.Windows.Forms.dll'
)
[RossDiagnostics.Native]::DpiAware()
$owners = @(Get-NetTCPConnection -State Listen -LocalPort 7497 -ErrorAction Stop |
    Where-Object { $_.LocalAddress -in @('127.0.0.1','0.0.0.0','::1','::') } |
    Select-Object -ExpandProperty OwningProcess -Unique)
if ($owners.Count -ne 1 -or $owners[0] -le 0) { throw 'ROSS_ONE_PAPER_API_LISTENER_REQUIRED' }
$window = [RossDiagnostics.Native]::FindTwsForProcess([uint32]$owners[0])
if ($window -eq [IntPtr]::Zero) { throw 'ROSS_MAIN_PAPER_TWS_WINDOW_NOT_FOUND' }

Write-Host "Switch to the main Paper TWS window. Leave the $VolumeSymbol Volume column visible and move the pointer off the watchlist cells."
Write-Host 'Waiting up to 75 seconds for TWS to be foreground and clear. The capture starts automatically when ready.'
$timer = [Diagnostics.Stopwatch]::StartNew()
$ready = 0
$previousRegion = $null
$result = 'TWS_DISPLAY_FOREGROUND_CHANGED'
$lastBlocker = $null
while ($timer.ElapsedMilliseconds -lt 75000) {
    $result = 'TWS_DISPLAY_FOREGROUND_CHANGED'
    if ([RossDiagnostics.Native]::GetAncestor([RossDiagnostics.Native]::GetForegroundWindow(), 2) -eq $window) {
        $result = 'TWS_CLIENT_AREA_UNAVAILABLE'
        $region = $null
        try { $region = [RossDiagnostics.Native]::ClientRegion($window) } catch { }
        if ($null -ne $region) {
            if ([RossDiagnostics.Native]::Unobscured($window, $region)) {
                $result = 'READY'
            } else {
                $result = 'TWS_DISPLAY_OBSCURED'
                $lastBlocker = [RossDiagnostics.Native]::DescribeFirstOverlap($window, $region)
            }
        }
    }
    if ($result -ceq 'READY') {
        if ($null -ne $previousRegion -and $region.Equals($previousRegion)) { $ready++ }
        else { $ready = 1 }
        $previousRegion = $region
        if ($ready -ge 3) { break }
    } else {
        $ready = 0
        $previousRegion = $null
    }
    Start-Sleep -Milliseconds 250
}
if ($ready -lt 3) {
    if ($result -ceq 'READY') { $result = 'TWS_CLIENT_AREA_NOT_STABLE' }
    [ordered]@{
        status = 'ROSS_DISPLAY_WAIT_EXPIRED_NO_CAPTURE_STARTED'
        window_status = $result
        last_observed_blocker = $lastBlocker
        PAPER_READY = $false
    } | ConvertTo-Json -Compress
    return
}
Write-Host 'Paper TWS passed the window check. Leave it visible and stationary.'
& (Join-Path $PSHOME 'powershell.exe') -NoProfile -ExecutionPolicy Bypass -File $runner `
    -ExpectedCommit $pin -ExpectedTree $tree -VolumeSymbol $VolumeSymbol -PythonExecutable $verifiedPython -LiveVolumeStream
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
}
