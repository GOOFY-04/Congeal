param([string]$TargetDir = 'target/depth-only-probe', [switch]$SkipCargo, [string]$GPU = 'RTX 4060')
$ErrorActionPreference = 'Stop'
Push-Location (Split-Path -Parent $PSScriptRoot)
try {
    $bin = if ($env:RM_METAL_BIN) { $env:RM_METAL_BIN } else { 'C:/Program Files/Metal Developer Tools/macos/bin' }
    $out = 'target/indirect'
    New-Item -ItemType Directory -Force -Path $out | Out-Null
    if (!$SkipCargo) {
        cargo +stable-x86_64-pc-windows-gnu build --release --locked --target-dir $TargetDir
        if ($LASTEXITCODE) { throw 'Rust build failed' }
    }
    Copy-Item -LiteralPath "$TargetDir/release/reverse_molten.dll" -Destination $out -Force
    & "$bin/metal.exe" '-std=macos-metal2.3' -target 'air64-apple-macosx13.0' -c tests/indirect.metal -o "$out/indirect.air"
    if ($LASTEXITCODE) { throw 'Metal compile failed' }
    & "$bin/metallib.exe" "$out/indirect.air" -o "$out/indirect.metallib"
    if ($LASTEXITCODE) { throw 'Metal link failed' }
    g++ -std=c++17 -Wall -Wextra -O2 -Iinclude tests/indirect.cpp src/Metal.cpp "$TargetDir/release/libreverse_molten.dll.a" -static -o "$out/indirect.exe"
    if ($LASTEXITCODE) { throw 'C++ build failed' }
    & "$out/indirect.exe" "$out/indirect.metallib" $GPU
    if ($LASTEXITCODE) { throw "Indirect validation failed with code $LASTEXITCODE" }
} finally {
    Pop-Location
}
