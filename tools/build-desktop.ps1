# Build the local .app launcher from the repository root. No guest binary is bundled.
[CmdletBinding()]
param(
    [string]$BackendDir = 'target/release',
    [switch]$BuildBackend
)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$project = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
Push-Location -LiteralPath $project
try {
    if ($BuildBackend) {
        if ($BackendDir -ne 'target/release') { throw 'Use the default backend folder with -BuildBackend.' }
        cargo +stable-x86_64-pc-windows-gnu build --release --locked --features multi-draw,grid-2d
        if ($LASTEXITCODE) { throw 'Backend build failed.' }
    }
    $binaries = @('reverse_molten.dll', 'congeal-stage.exe')
    foreach ($file in $binaries) {
        if (-not (Test-Path -LiteralPath (Join-Path $BackendDir $file) -PathType Leaf)) {
            throw "Missing $file. Build the current backend or pass -BuildBackend."
        }
    }
    dotnet publish desktop/Congeal.csproj --configuration Release --output dist/Congeal
    if ($LASTEXITCODE) { throw 'Desktop build failed.' }
    $destination = New-Item -Path 'dist/Congeal/runtime' -ItemType Directory -Force
    foreach ($file in $binaries) {
        $source = Join-Path $BackendDir $file
        $output = Join-Path $destination.FullName $file
        Copy-Item -LiteralPath $source -Destination $output -Force
        if ((Get-FileHash -LiteralPath $source).Hash -ne (Get-FileHash -LiteralPath $output).Hash) {
            throw "Copy verification failed for $file."
        }
    }
    if (-not (Test-Path -LiteralPath 'target/guest-engine/vectors/unicorn.dll' -PathType Leaf)) {
        Write-Warning 'Build the CPU engine with tools/build-guest-engine.ps1 -Vectors before launching.'
    }
    Write-Output 'Desktop launcher built at dist/Congeal/Congeal.exe'
}
finally {
    Pop-Location
}
