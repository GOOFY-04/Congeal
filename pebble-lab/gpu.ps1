$ErrorActionPreference='Stop'
Push-Location -LiteralPath $PSScriptRoot
try {
    $tool='C:\Program Files\Metal Developer Tools\macos\bin'
    if($env:RM_METAL_BIN){$tool=$env:RM_METAL_BIN}
    & "$tool\metal.exe" '-std=macos-metal2.3' -target 'air64-apple-macosx13.0' -fno-fast-math -c build/Pebble.metal -o build/Pebble.air *>out/metal.log
    if($LASTEXITCODE){throw 'MSL compilation failed'}
    & "$tool\metallib.exe" build/Pebble.air -o build/Pebble.metallib *>>out/metal.log
    if($LASTEXITCODE){throw 'AIR library failed'}
    Get-Content build/Pebble.metal |ForEach-Object { if($_ -match '^(vertex|fragment) \w+ (\w+)\('){$Matches[2]} } |Set-Content build/functions.txt -Encoding ascii
    & g++.exe -std=c++20 -O2 -I../dist/include graphics.cpp build/Sky.lib -L../dist/lib -lReverseMoltenCpp -lreverse_molten -static -o build/pebble-gpu.exe
    if($LASTEXITCODE){throw 'probe build failed'}
    & build/pebble-gpu.exe 2>&1 |Tee-Object out/gpu.log
    if($LASTEXITCODE){throw "GPU test failed $LASTEXITCODE"}
    foreach($i in 0..2){
        ffmpeg.exe -y -v error -f rawvideo -pix_fmt bgra -s 800x450 -i "out/sky$i.bgra" -frames:v 1 -pix_fmt rgb24 "out/sky$i.png"
        if($LASTEXITCODE){throw 'PNG export failed'}
    }
}finally{Pop-Location}
