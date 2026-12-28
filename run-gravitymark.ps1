param(
    [string]$App = 'target/gravitymark/GravityMark Installer/GravityMark_1.89.app',
    [switch]$Msl23,
    [switch]$RetryOptimization,
    [switch]$CheckStartup,
    [switch]$FirstFrame,
    [switch]$Benchmark,
    [switch]$TimedSlices,
    [switch]$SkipBuild,
    [ValidateRange(1,240)][int]$SceneLimit = 12,
    [ValidateRange(1,86400)][int]$TimeoutSeconds,
    [string]$Save,
    [string]$MetalManifest,
    [string]$ManifestSha256,
    [string]$CaptureMsl,
    [string]$Gpu = '4060',
    [string]$Engine,
    [string]$Backend,
    [string]$NativeBridge,
    [switch]$NativeImports,
    [switch]$NativePixelStats,
    [switch]$ParallelValidation,
    [switch]$ParallelReadback,
    [switch]$OverlapPresent,
    [switch]$Window,
    [switch]$Swapchain,
    [switch]$ReferenceImage,
    [int[]]$CaptureAt = @(),
    [int[]]$CaptureMs = @(),
    [ValidateRange(1,120)][int]$RevealAt = 1,
    [ValidateRange(1, 128)][int]$SampleEvery = 1,
    [switch]$HighQoS,
    [switch]$PreferPerformanceCores,
    [switch]$ProfileBlocks,
    [switch]$VerifyOnly,
    [switch]$CheckPublished
)
$ErrorActionPreference = 'Stop'
Push-Location $PSScriptRoot
try {
    if ($Benchmark -and ($FirstFrame -or $CheckStartup)) {
        throw 'Run -Benchmark separately from -FirstFrame and -CheckStartup.'
    }
    if (!(Test-Path -LiteralPath "$App/Contents/MacOS/GravityMark" -PathType Leaf)) {
        throw "Supply the extracted, original GravityMark 1.89 macOS bundle with -App. See GRAVITYMARK.md."
    }
    if ($Swapchain) { $Window = $true }
    if ($RevealAt -ne 1 -and !$Window) { throw '-RevealAt needs -Window or -Swapchain.' }
    if ($SampleEvery -ne 1 -and !$Swapchain) { throw '-SampleEvery needs -Swapchain.' }
    if ($CaptureAt.Count -gt 32 -or ($CaptureAt.Count -and
        (($CaptureAt | Sort-Object -Unique | Measure-Object).Count -ne $CaptureAt.Count -or
        ($CaptureAt | Where-Object { $_ -lt 1 -or $_ -gt 999999 -or ($_ -gt 2 -and ($_ - 1) % $SampleEvery) } | Measure-Object).Count))) {
        throw 'Use up to 32 unique positive scene numbers on the readback cadence.'
    }
    if ($CaptureMs.Count -and ($CaptureAt.Count -or $CaptureMs.Count -gt 32 -or
        ($CaptureMs | Sort-Object -Unique | Measure-Object).Count -ne $CaptureMs.Count -or
        ($CaptureMs | Where-Object { $_ -lt 0 -or $_ -gt 999999 } | Measure-Object).Count)) {
        throw 'Use up to 32 unique elapsed milliseconds from 0 to 999999 without -CaptureAt.'
    }
    if ($CheckPublished -and ($CaptureAt.Count -or $CaptureMs.Count)) { throw '-CheckPublished excludes extra captures.' }
    $general = $CaptureAt.Count -or $CaptureMs.Count -or $Save -or $MetalManifest -or $ManifestSha256 -or $CaptureMsl -or $VerifyOnly -or
        $CheckPublished -or $NativeImports -or $NativePixelStats -or $ParallelValidation -or $HighQoS -or $PreferPerformanceCores -or $Engine -or
        $Backend -or $NativeBridge -or $ProfileBlocks -or $ParallelReadback -or $OverlapPresent -or $Window -or $ReferenceImage -or
        $PSBoundParameters.ContainsKey('Gpu')
    if ($general) {
        if (!$Benchmark -or !$Save -or $RetryOptimization -or $PSBoundParameters.ContainsKey('SceneLimit')) {
            throw 'Use -Benchmark -Save DIR for the general launcher. Omit -RetryOptimization and -SceneLimit.'
        }
        if ($MetalManifest -or $ManifestSha256) {
            if (!$MetalManifest -or $ManifestSha256 -notmatch '^[0-9a-fA-F]{64}$' -or $Msl23 -or $CaptureMsl) {
                throw 'Exact replay requires -MetalManifest FILE and -ManifestSha256 DIGEST without -Msl23 or -CaptureMsl.'
            }
            $actual = (Get-FileHash -Algorithm SHA256 -LiteralPath $MetalManifest).Hash
            if ($actual -ne $ManifestSha256) { throw 'Metal manifest digest mismatch.' }
        } elseif (!$Msl23) {
            throw 'Choose a trusted Metal manifest or explicitly enable -Msl23.'
        }
        if ($CheckPublished -and !$VerifyOnly) { throw '-CheckPublished needs -VerifyOnly.' }
        if ($CheckPublished -and $Window) { throw '-CheckPublished only accepts offscreen runs.' }
        if ($NativeBridge -and !$NativeImports) { throw '-NativeBridge requires -NativeImports.' }
        if ($ParallelValidation -and !$NativePixelStats) { throw '-ParallelValidation requires -NativePixelStats.' }
        if (!$SkipBuild -and !$VerifyOnly -and !$Backend) {
            & cargo +stable-x86_64-pc-windows-gnu build --release --locked
            if ($LASTEXITCODE) { throw 'Vulkan backend build failed' }
        }
        $flags = @('-I', '-B', '-u', 'tests/general_graphics.py', '--app', $App, '--gpu', $Gpu, '--save', $Save)
        if ($MetalManifest) { $flags += @('--metal-manifest', $MetalManifest, '--manifest-sha256', $ManifestSha256) }
        if ($CaptureMsl) { $flags += @('--capture-msl', $CaptureMsl) }
        if ($Engine) { $flags += @('--engine', $Engine) }
        if ($Backend) { $flags += @('--backend', $Backend) }
        if ($NativeBridge) { $flags += @('--native-bridge', $NativeBridge) }
        if ($NativeImports) { $flags += '--native-imports' }
        if ($NativePixelStats) { $flags += '--native-pixel-stats' }
        if ($ParallelValidation) { $flags += '--parallel-validation' }
        if ($ParallelReadback) { $flags += '--parallel-readback' }
        if ($OverlapPresent) { $flags += '--overlap-present' }
        if ($ReferenceImage) { $flags += '--reference' }
        foreach ($frame in $CaptureAt) { $flags += @('--capture-at', $frame) }
        foreach ($time in $CaptureMs) { $flags += @('--capture-ms', $time) }
        if ($Window) { $flags += '--window' }
        if ($PSBoundParameters.ContainsKey('RevealAt')) { $flags += @('--reveal-at', $RevealAt) }
        if ($Swapchain) { $flags += @('--swapchain', '--sample-every', $SampleEvery) }
        if ($HighQoS) { $flags += '--high-qos' }
        if ($PreferPerformanceCores) { $flags += '--prefer-performance-cores' }
        if ($ProfileBlocks) { $flags += '--profile-blocks' }
        if ($VerifyOnly) { $flags += '--verify-only' }
        if ($CheckPublished) { $flags += '--check-published' }
        if ($PSBoundParameters.ContainsKey('TimeoutSeconds')) { $flags += @('--timeout', $TimeoutSeconds) }
        & python.exe @flags
        exit $LASTEXITCODE
    }
    if (!$SkipBuild) {
        cargo +stable-x86_64-pc-windows-gnu build --release --locked --target-dir target/depth-only-probe
        if ($LASTEXITCODE) { throw 'ReverseMolten build failed' }
        New-Item -ItemType Directory -Path pebble-lab/build -Force | Out-Null
        Copy-Item -LiteralPath target/depth-only-probe/release/reverse_molten.dll -Destination pebble-lab/build -Force
    }
    $flags = @('tests/gravitymark.py', '--app', $App)
    if ($PSBoundParameters.ContainsKey('TimeoutSeconds')) { $flags += @('--timeout', $TimeoutSeconds) }
    if ($Msl23) { $flags += '--msl23' }
    if ($RetryOptimization) { $flags += '--retry-optimization' }
    if ($CheckStartup) { $flags += '--check-startup' }
    if ($FirstFrame) { $flags += @('--first-frame', '--scene-limit', $SceneLimit) }
    if ($Benchmark) { $flags += '--benchmark' }
    if ($TimedSlices) { $flags += '--timed-slices' }
    & python.exe -u @flags
    $code = $LASTEXITCODE
} finally {
    Pop-Location
}
exit $code
