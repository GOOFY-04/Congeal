param([string]$Project=$PSScriptRoot)
$ErrorActionPreference='Stop'
Push-Location -LiteralPath $Project
try {
$Project=$PWD.Path
$config=Get-Content -LiteralPath upstream.json -Raw | ConvertFrom-Json
New-Item -ItemType Directory -Force -Path upstream | Out-Null
$tree=gh api "repos/$($config.repo)/git/trees/$($config.revision)?recursive=1" | ConvertFrom-Json
if($LASTEXITCODE -ne 0 -or $tree.truncated -or $tree.sha -ne $config.revision){throw "Cannot obtain pinned tree"}
$objects=@{}
foreach($item in $tree.tree){$objects[$item.path]=$item.sha}
$entries=foreach($entry in $config.files.PSObject.Properties){
    $expected=$objects[$entry.Name]
    if (!$expected){throw "Upstream file missing: $($entry.Name)"}
    [pscustomobject]@{path=$entry.Name;name=$entry.Value;sha=$expected;repo=$config.repo;rev=$config.revision;base=$Project}
}
$entries | ForEach-Object -Parallel {
    $dest=Join-Path $_.base ('upstream/'+$_.name)
    if(!(Test-Path -LiteralPath $dest) -or (git hash-object --no-filters $dest) -ne $_.sha){
        curl.exe --silent --show-error --fail --location --retry 2 --max-time 45 "https://raw.githubusercontent.com/$($_.repo)/$($_.rev)/$($_.path)" -o $dest
        if($LASTEXITCODE -ne 0){throw "Download failed: $dest"}
    }
} -ThrottleLimit 6
foreach($entry in $entries){
    $dest=Join-Path $Project ('upstream/'+$entry.name)
    if(!(Test-Path -LiteralPath $dest) -or (git hash-object --no-filters $dest) -ne $entry.sha){throw "Git hash mismatch: $dest"}
    Write-Output "$($entry.sha)  $($entry.name)"
}
} finally { Pop-Location }
