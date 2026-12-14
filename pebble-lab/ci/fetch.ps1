param(
    [Parameter(Mandatory)] [long]$Id,
    [Parameter(Mandatory)] [string]$Repository
)
$ErrorActionPreference='Stop'
Push-Location (Split-Path $PSScriptRoot -Parent)
try {
    $dir="input/actions-$Id"
    $path=Join-Path $dir 'Pebble-arm64.zip'
    if(!(Test-Path -LiteralPath $path)){
        gh run download $Id --repo $Repository --name Pebble-arm64 --dir $dir
        if($LASTEXITCODE){throw 'Actions download failed'}
    }
    $rev=(Get-Content -LiteralPath "$dir/revision.txt" -Raw).Trim()
    if($rev -cne '2419b8d60f5bcdd99acb3b6b65e3a87d0b34e109'){throw "unexpected revision $rev"}
    foreach($f in 'Pebble-arm64.zip','pebsmoke'){
        $sha=(Get-FileHash -LiteralPath "$dir/$f" -Algorithm SHA256).Hash.ToLower()
        if((Get-Content -LiteralPath "$dir/SHA256SUMS") -cnotcontains "$sha  $f"){throw "failed checksum for $f"}
        Write-Output "Verified $f $sha"
    }
    if(!(Test-Path -LiteralPath "$dir/Pebble.app/Contents/MacOS/Pebble")){
        Expand-Archive -LiteralPath $path -DestinationPath $dir
    }
    if(!(Test-Path -LiteralPath "$dir/tests/smoke.txt")){
        gh run download $Id --repo $Repository --name Pebble-tests --dir "$dir/tests"
        if($LASTEXITCODE){Write-Warning "Native tests not available yet";return}
    }
    Get-Content -LiteralPath "$dir/tests/smoke.txt" -Tail 3 -ErrorAction SilentlyContinue
    Get-Content -LiteralPath "$dir/tests/display.txt","$dir/tests/launch.txt" -ErrorAction SilentlyContinue -Tail 8
} finally {Pop-Location}
