param([switch]$SkipBuild)
$ErrorActionPreference='Stop'
Push-Location -LiteralPath $PSScriptRoot
try {
    if(!$SkipBuild){
        Push-Location ..
        try {
            & cargo +stable-x86_64-pc-windows-gnu build --release --locked --offline
            if($LASTEXITCODE){throw "Rust build failed"}
        } finally { Pop-Location }
        Copy-Item -LiteralPath ../target/release/reverse_molten.dll -Destination build/ -Force
        & g++.exe -std=c++20 -O2 -Wall -I../include terrain.cpp ../target/release/libreverse_molten.dll.a -static -o build/terrain.exe
        if($LASTEXITCODE){throw "terrain host build failed"}
    }
    & ./build/terrain.exe 2>&1 |Tee-Object out/terrain.log
    if($LASTEXITCODE){throw "Vulkan terrain test failed $LASTEXITCODE"}
    foreach($i in 0..1){
        & ffmpeg.exe -y -v error -f rawvideo -pix_fmt bgra -s 1280x720 -i "out/terrain$i.bgra" -frames:v 1 -pix_fmt rgb24 "out/terrain$i.png"
        if($LASTEXITCODE){throw "terrain capture failed"}
    }
} finally { Pop-Location }
