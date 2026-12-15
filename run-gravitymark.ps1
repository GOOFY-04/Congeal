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
    [ValidateRange(1,86400)][int]$TimeoutSeconds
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
    python -u @flags
    $code = $LASTEXITCODE
} finally {
    Pop-Location
}
exit $code
