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
    g++ -std=c++17 -Wall -Wextra -O2 -Iinclude -c src/Metal.cpp -o "$out/Metal.o"
    if ($LASTEXITCODE) { throw 'C++ frontend build failed' }
    foreach ($case in 'indirect', 'mrt') {
        & "$bin/metal.exe" '-std=macos-metal2.3' -target 'air64-apple-macosx13.0' -c "tests/$case.metal" -o "$out/$case.air"
        if ($LASTEXITCODE) { throw "$case Metal compile failed" }
        & "$bin/metallib.exe" "$out/$case.air" -o "$out/$case.metallib"
        if ($LASTEXITCODE) { throw "$case Metal link failed" }
        g++ -std=c++17 -Wall -Wextra -O2 -Iinclude "tests/$case.cpp" "$out/Metal.o" "$TargetDir/release/libreverse_molten.dll.a" -static -o "$out/$case.exe"
        if ($LASTEXITCODE) { throw "$case C++ build failed" }
        & "$out/$case.exe" "$out/$case.metallib" $GPU
        if ($LASTEXITCODE) { throw "$case validation failed with code $LASTEXITCODE" }
    }
} finally {
    Pop-Location
}
