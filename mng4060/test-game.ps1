$ErrorActionPreference='Stop'
Push-Location -LiteralPath $PSScriptRoot
try {
    $exe=(Resolve-Path -LiteralPath play/PongMetal.exe).Path
    $proc=Start-Process -FilePath $exe -WorkingDirectory (Split-Path $exe) -ArgumentList '--audit' -WindowStyle Hidden -PassThru
    $modules=@()
    $samples=@()
    $until=[DateTime]::Now.AddSeconds(60)
    while(!$proc.HasExited -and [DateTime]::Now -lt $until){
        try{
            $proc.Refresh()
            $modules+=$proc.Modules | Where-Object ModuleName -match '^(vulkan-1|nvoglv64|reverse_molten|swiftCore|Foundation)\.dll$' | Select-Object -ExpandProperty ModuleName
            if($modules -contains 'nvoglv64.dll'){
            $samples+=Get-CimInstance -ClassName Win32_PerfFormattedData_GPUPerformanceCounters_GPUEngine -Filter "Name LIKE 'pid_$($proc.Id)_%'" -OperationTimeoutSec 4 -ErrorAction Stop |
                Where-Object {$_.Name -like "pid_$($proc.Id)_*" -and $_.UtilizationPercentage -gt 0} |
                Select-Object Name,UtilizationPercentage
            }
        } catch {Write-Verbose $_.Exception.Message}
        Start-Sleep -Milliseconds 300
    }
    if(!$proc.HasExited){throw "game audit timed out, PID $($proc.Id)"}
    $log=Get-Content -LiteralPath output/game-test.log
    $log
    if($proc.ExitCode -ne 0 -or $log[0] -ne "pid=$($proc.Id) audit=1" -or $log[-1] -notmatch '^PASS '){throw "PongMetal audit failed. Exit code $($proc.ExitCode)"}
    $records=@("PID $($proc.Id)","Loaded modules",($modules | Sort-Object -Unique),"Windows per-process GPU engine samples (%)",($samples | ForEach-Object {"$($_.Name) $($_.UtilizationPercentage)"}))
    $records | ForEach-Object {$_} | Set-Content output/gpu.log -Encoding utf8
    if(Get-Command ffmpeg.exe -ErrorAction SilentlyContinue){
        foreach($img in 'match','original','fxaa','waiting','score','end'){
            & ffmpeg.exe -v error -y -i "output/$img.bmp" -frames:v 1 -pix_fmt rgb24 "output/$img.png"
            if($LASTEXITCODE -ne 0){throw "frame export failed: $img"}
        }
    }
} finally {Pop-Location}
