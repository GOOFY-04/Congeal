param(
    [ValidateSet('Both','GNU','MSVC')] [string]$Frontend = 'Both',
    [switch]$Offline,
    [switch]$SkipShaders,
    [string]$MetalBin = $(if($env:RM_METAL_BIN){$env:RM_METAL_BIN}else{'C:/Program Files/Metal Developer Tools/macos/bin'})
)
$ErrorActionPreference='Stop'
function Confirm-CompilerExitCode([string]$Stage) {
    if ($LASTEXITCODE -ne 0) {throw "$Stage failed with code $LASTEXITCODE"}
}
Push-Location $PSScriptRoot
try {
    $flags=@('build','--release','--locked')
    if($Offline){$flags += '--offline'}
    & cargo +stable-x86_64-pc-windows-gnu @flags
    Confirm-CompilerExitCode 'Vulkan backend'
    foreach($dir in 'dist/bin','dist/lib','dist/include','dist/examples','dist/licenses'){
        New-Item -ItemType Directory -Path $dir -Force | Out-Null
    }
    Copy-Item -LiteralPath 'target/release/reverse_molten.dll' -Destination 'dist/bin/' -Force
    Copy-Item -Path 'include/*' -Destination 'dist/include' -Recurse -Force
    if(Test-Path -LiteralPath 'examples'){Copy-Item -Path 'examples/*' -Destination 'dist/examples/' -Force}
    Copy-Item -Path 'licenses/*' -Destination 'dist/licenses' -Force
    foreach($doc in 'README.md','LICENSE','THIRD_PARTY.md','ReverseMoltenConfig.cmake','Cargo.lock'){
        if(Test-Path -LiteralPath $doc){Copy-Item -LiteralPath $doc -Destination 'dist/' -Force}
    }
    New-Item -ItemType Directory -Path 'dist/docs/media' -Force | Out-Null
    Copy-Item -LiteralPath 'docs/SDK.md' -Destination 'dist/docs/' -Force
    Copy-Item -Path 'docs/media/*-LICENSE.txt' -Destination 'dist/docs/media/' -Force
    if($Frontend -ne 'MSVC'){
        Copy-Item -LiteralPath 'target/release/libreverse_molten.dll.a' -Destination 'dist/lib/' -Force
        & g++.exe -std=c++17 -O2 -Wall -Wextra -Iinclude -c src/Metal.cpp -o target/Metal-gnu.o
        Confirm-CompilerExitCode 'MinGW C++ frontend'
        & ar.exe rcs dist/lib/libReverseMoltenCpp.a target/Metal-gnu.o
        Confirm-CompilerExitCode 'MinGW archive'
        if(Test-Path -LiteralPath 'examples/Studio.cpp'){
            # A previous MSVC build may have left an older reverse_molten.lib in the same directory.
            & g++.exe -std=c++17 -O2 -Wall -Wextra -Iinclude examples/Studio.cpp dist/lib/libReverseMoltenCpp.a dist/lib/libreverse_molten.dll.a -static -o dist/bin/Studio-gnu.exe
            Confirm-CompilerExitCode 'MinGW Studio'
        }
    }
    if($Frontend -ne 'GNU'){
        $api=Get-Content -LiteralPath 'include/ReverseMolten/API.hpp' -Raw
        $names=[regex]::Matches($api,'\b(rm_[a-z0-9_]+)\s*\(') | ForEach-Object { $_.Groups[1].Value }
        @('LIBRARY reverse_molten.dll','EXPORTS') + $names | Set-Content -LiteralPath 'target/reverse_molten.def' -Encoding ascii
        & .\build-msvc.cmd
        Confirm-CompilerExitCode 'MSVC frontend'
    }
    if(!$SkipShaders){
        & (Join-Path $MetalBin 'metal.exe') '-std=macos-metal2.3' '-target' 'air64-apple-macosx13.0' '-c' 'examples/Studio.metal' '-o' 'target/Studio.air'
        Confirm-CompilerExitCode 'MSL compiler'
        & (Join-Path $MetalBin 'metallib.exe') target/Studio.air -o dist/bin/Studio.metallib
        Confirm-CompilerExitCode 'Metal library'
    }
    Write-Output "ReverseMolten SDK: $PSScriptRoot\dist"
} finally { Pop-Location }
