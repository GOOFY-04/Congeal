param([string]$TargetDir = 'target/grid', [string]$Gpu = 'RTX 4060',
      [switch]$Dynamic, [switch]$SkipCargo)
$ErrorActionPreference = 'Stop'
Push-Location (Split-Path -Parent $PSScriptRoot)
try {
    $bin = if ($env:RM_METAL_BIN) { $env:RM_METAL_BIN } else { Join-Path $env:ProgramFiles 'Metal Developer Tools/macos/bin' }
    $layout = if ($Dynamic) { 'dynamic' } else { 'fixed' }
    $features = if ($Dynamic) { 'gpu-profile' } else { 'grid-2d,gpu-profile' }
    if (!$SkipCargo) {
        cargo +stable-x86_64-pc-windows-gnu build --release --locked --features $features --target-dir $TargetDir
        if ($LASTEXITCODE) { throw 'Rust build failed' }
    }
    & "$bin/metal.exe" '-std=macos-metal2.3' -target 'air64-apple-macosx13.0' -c tests/grid.metal -o "$TargetDir/grid.air"
    if ($LASTEXITCODE) { throw 'Metal compile failed' }
    & "$bin/metallib.exe" "$TargetDir/grid.air" -o "$TargetDir/grid.metallib"
    if ($LASTEXITCODE) { throw 'Metal link failed' }
    python -I -B tests/grid.py --gpu $Gpu --metallib "$TargetDir/grid.metallib" --layout $layout --backend "$TargetDir/release/reverse_molten.dll"
    if ($LASTEXITCODE) { throw 'Grid validation failed' }
} finally {
    Pop-Location
}
