param([switch]$Rebuild,[switch]$Window,[switch]$SkipWorld,[switch]$SkipNative)
$ErrorActionPreference='Stop'
$priorWindow=$env:PEBBLE_WINDOW_TEST
Push-Location $PSScriptRoot
function Assert-PebbleResult([string]$test) {
    if($LASTEXITCODE){throw "$test failed ($LASTEXITCODE), see out/"}
}
try {
    foreach($dir in 'build','out'){
        New-Item -ItemType Directory -Force -Path $dir |Out-Null
    }
    if(!(Test-Path -LiteralPath 'build/deps/unicorn/__init__.py')){
        $wheel='build/unicorn-2.1.4-cp37-abi3-win_amd64.whl'
        if(!(Test-Path -LiteralPath $wheel)){
            python -m pip download --only-binary=:all: --no-deps --dest build unicorn==2.1.4
            Assert-PebbleResult 'Unicorn download'
        }
        if((Get-FileHash -LiteralPath $wheel).Hash -ne 'D7107500C64CE5C168FBFF6BEF9485B5DB1350050036F4CEA568650CF8BDBDF5'){
            throw 'unexpected Windows x64 wheel'
        }
        python -m pip install --no-deps --target build/deps $wheel
        Assert-PebbleResult 'Unicorn'
    }
    if($Rebuild){
        & ./core.cmd
        Assert-PebbleResult 'pebsmoke build and run'
        & ./probe.cmd
        Assert-PebbleResult 'Swift functions'
        & ./cross.cmd
        Assert-PebbleResult 'Mach-O guests'
        & ./world.cmd
        Assert-PebbleResult 'World'
        & ./compile-play.cmd release
        Assert-PebbleResult 'Swift interactive'
        & ./gpu.ps1
        & ./terrain.ps1
        & g++.exe -std=c++20 -O2 -Wall -I../include play.cpp ../target/release/libreverse_molten.dll.a -static -shared -lgdi32 -luser32 -o build/LabGraphics.dll
        Assert-PebbleResult 'Win32 host'
    }else{
        & ./core.cmd run
        Assert-PebbleResult 'pebsmoke'
        if(!$SkipWorld){
            & ./world.cmd run
            Assert-PebbleResult 'World'
        }
        & ./terrain.ps1 -SkipBuild
    }
    Get-Content out/pebsmoke.log -Tail 2
    if(!(Select-String -Path out/pebsmoke.log -Pattern '461 passed, 0 failed' -Quiet)){throw 'golden baseline mismatch'}
    if(!$Rebuild){ & ./gpu.ps1 }
    if($Window){$env:PEBBLE_WINDOW_TEST='1'}
    if(!$SkipWorld){
        & ./play.cmd --walk
        Assert-PebbleResult '48-frame walk'
        Get-Content out/walk.log -Tail 5
    }
    python -u darwin/check.py *>out/darwin.log
    Assert-PebbleResult 'Guest probes'
    & ffmpeg.exe -y -v error -f rawvideo -pix_fmt bgra -s 320x180 -i out/arm-chained.bgra -frames:v 1 -pix_fmt rgb24 out/arm-sky.png
    Assert-PebbleResult 'ARM frame'
    if(!$SkipNative){
        $dir='input/actions-48993928041'
        if(!(Test-Path "$dir/tests/NativeHash")){throw 'Missing local Actions artifacts. See README.'}
        python -u darwin/native_cases.py $dir *>out/native-cases.log
        Assert-PebbleResult 'Apple binary functions'
        python -u darwin/real.py "$dir/Pebble.app" "$dir/pebsmoke" "$dir/tests/NativeHash" *>out/real.log
        if($LASTEXITCODE -notin @(0,2)){throw 'diagnostic crashed'}
        if($LASTEXITCODE -eq 2){Write-Warning 'Full native launch blocked. See out/real.log for the missing imports.'}
    }
    Write-Output 'Finished local tests. Check the native launch diagnosis separately.'
}finally{$env:PEBBLE_WINDOW_TEST=$priorWindow;Pop-Location}
