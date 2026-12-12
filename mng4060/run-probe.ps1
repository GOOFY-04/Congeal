$ErrorActionPreference='Stop'
Push-Location -LiteralPath $PSScriptRoot
try{
    & ./prepare.ps1
    & g++.exe -std=c++20 -O2 -I../dist/include probe.cpp -L../dist/lib -lReverseMoltenCpp -lreverse_molten -static -o generated/probe.exe
    if($LASTEXITCODE -ne 0){throw 'probe compiler error'}
    Copy-Item -LiteralPath ../dist/bin/reverse_molten.dll -Destination generated -Force
    & generated/probe.exe 2>&1 | Tee-Object -FilePath output/aa.log
    $rc=$LASTEXITCODE
    & generated/probe.exe bc2 2>&1 | Tee-Object -FilePath output/bc2.log
    if($LASTEXITCODE -ne 0 -or $rc -ne 0){throw 'GPU probe failed, inspect output/*.log'}
} finally {Pop-Location}
