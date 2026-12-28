# Run the real launcher with a local stand-in for the Python process.
# No GPU, guest files, network or shell-wide environment changes.
$ErrorActionPreference = 'Stop'
$scriptFile = Join-Path (Split-Path $PSScriptRoot) 'run-gravitymark.ps1'
$root = Join-Path ([System.IO.Path]::GetTempPath()) ('congeal gravity ' + [guid]::NewGuid())
$executable = Join-Path $root 'probe.app/Contents/MacOS/GravityMark'
$manifest = Join-Path $root 'sample manifest.json'
$probe = @{ Sent = @() }
function python.exe {
    $probe.Sent = $args
    $global:LASTEXITCODE = 0
}
function Assert-GravityMarkFlag([bool]$Condition, [string]$Reason) {
    if (!$Condition) { throw $Reason }
}
try {
    New-Item -ItemType Directory -Path (Split-Path $executable) | Out-Null
    New-Item -ItemType File -Path $executable | Out-Null
    Set-Content -LiteralPath $manifest -Value '{}' -Encoding ascii
    $digest = (Get-FileHash -Algorithm SHA256 -LiteralPath $manifest).Hash.ToLowerInvariant()
    $base = @{ App = Join-Path $root 'probe.app'; SkipBuild = $true; Benchmark = $true }
    $exact = @{ Save = 'run with spaces'; MetalManifest = $manifest; ManifestSha256 = $digest }
    & $scriptFile @base @exact -VerifyOnly -CheckPublished -NativeImports -PreferPerformanceCores -HighQoS
    $sent = $probe.Sent
    foreach ($arg in ('tests/general_graphics.py', '--native-imports', '--high-qos', '--prefer-performance-cores',
                      '--verify-only', '--check-published', '--metal-manifest', $manifest, $digest, $exact.Save)) {
        Assert-GravityMarkFlag ($sent -ccontains $arg) "Missing argument $arg"
    }
    Assert-GravityMarkFlag ($sent -notcontains '--msl23' -and $sent -notcontains '--capture-msl') 'Changed shader mode'
    Assert-GravityMarkFlag ($sent -notcontains '--native-pixel-stats' -and
        $sent -notcontains '--parallel-validation') 'Unexpected validation override'
    & $scriptFile @base @exact -ReferenceImage
    Assert-GravityMarkFlag ($probe.Sent -ccontains '--reference') 'Missing benchmark image'
    & $scriptFile @base @exact -NativePixelStats
    Assert-GravityMarkFlag ($probe.Sent -ccontains '--native-pixel-stats' -and
        $probe.Sent -notcontains '--parallel-validation') 'Missing synchronous validation'
    & $scriptFile @base @exact -NativePixelStats -ParallelValidation
    Assert-GravityMarkFlag ($probe.Sent -ccontains '--native-pixel-stats' -and
        $probe.Sent -ccontains '--parallel-validation') 'Missing parallel validation'
    Assert-GravityMarkFlag ($probe.Sent -notcontains '--parallel-readback' -and
        $probe.Sent -notcontains '--overlap-present') 'Unexpected GPU scheduling override'
    Assert-GravityMarkFlag ($probe.Sent -notcontains '--window') 'Unexpected Win32 preview'
    & $scriptFile @base @exact -Window -OverlapPresent -VerifyOnly
    Assert-GravityMarkFlag ($probe.Sent -ccontains '--window' -and
        $probe.Sent -ccontains '--overlap-present' -and
        $probe.Sent -ccontains '--verify-only') 'Missing windowed replay check'
    & $scriptFile @base @exact -Swapchain -SampleEvery 64 -OverlapPresent
    Assert-GravityMarkFlag ($probe.Sent -ccontains '--swapchain' -and $probe.Sent -ccontains '--window' -and
        $probe.Sent -ccontains '--sample-every' -and $probe.Sent -contains '64') 'Missing Vulkan sampling'
    Assert-GravityMarkFlag ($probe.Sent -notcontains '--reveal-at') 'Expected automatic reveal'
    & $scriptFile @base @exact -Window -RevealAt 1
    Assert-GravityMarkFlag ($probe.Sent -ccontains '--reveal-at' -and $probe.Sent -contains '1') 'Missing immediate reveal'
    & $scriptFile @base @exact -Swapchain -SampleEvery 64 -RevealAt 5 -CaptureAt 1,2,65
    Assert-GravityMarkFlag ($probe.Sent -ccontains '--reveal-at' -and $probe.Sent -contains '5') 'Missing reveal scene'
    Assert-GravityMarkFlag ((@($probe.Sent | Where-Object { $_ -ceq '--capture-at' })).Count -eq 3 -and
        $probe.Sent -contains '65') 'Missing selected captures'
    & $scriptFile @base @exact -Swapchain -SampleEvery 2 -CaptureMs 0,139500,141200 -VerifyOnly
    Assert-GravityMarkFlag ((@($probe.Sent | Where-Object { $_ -ceq '--capture-ms' })).Count -eq 3 -and
        $probe.Sent -contains '0' -and $probe.Sent -contains '141200' -and
        $probe.Sent -notcontains '--capture-at') 'Missing timed captures'
    & $scriptFile @base @exact -ParallelReadback
    Assert-GravityMarkFlag ($probe.Sent -ccontains '--parallel-readback' -and
        $probe.Sent -notcontains '--overlap-present') 'Missing worker readback mode'
    & $scriptFile @base @exact -OverlapPresent -VerifyOnly
    Assert-GravityMarkFlag ($probe.Sent -ccontains '--overlap-present' -and
        $probe.Sent -ccontains '--verify-only' -and
        $probe.Sent -notcontains '--parallel-readback') 'Missing scheduled presentation verification'
    & $scriptFile @base @exact -NativePixelStats -ParallelValidation -OverlapPresent -ParallelReadback
    foreach ($arg in ('--native-pixel-stats', '--parallel-validation', '--overlap-present', '--parallel-readback')) {
        Assert-GravityMarkFlag ($probe.Sent -ccontains $arg) "Missing combined option $arg"
    }
    $invalid = @(
        ($exact + @{ RevealAt = 5 }),
        ($exact + @{ Window = $true; RevealAt = 0 }),
        ($exact + @{ Swapchain = $true; RevealAt = 121 }),
        ($exact + @{ CaptureMs = 1,2,2 }),
        ($exact + @{ CaptureMs = -1 }),
        ($exact + @{ CaptureMs = 1000000 }),
        ($exact + @{ CaptureMs = 0..32 }),
        ($exact + @{ CaptureMs = 0; CaptureAt = 1 }),
        ($exact + @{ CaptureMs = 50; CheckPublished = $true; VerifyOnly = $true }),
        ($exact + @{ CaptureAt = 1,2,2 }),
        ($exact + @{ CaptureAt = 0 }),
        ($exact + @{ CaptureAt = 1..33 }),
        ($exact + @{ CaptureAt = 2; CheckPublished = $true; VerifyOnly = $true }),
        ($exact + @{ CaptureAt = 3; Swapchain = $true; SampleEvery = 64 }),
        ($exact + @{ ParallelValidation = $true }),
        ($exact + @{ Window = $true; VerifyOnly = $true; CheckPublished = $true }),
        @{ Window = $true; Msl23 = $true },
        ($exact + @{ Window = $true; SampleEvery = 4 }),
        ($exact + @{ Swapchain = $true; SampleEvery = 0 }),
        ($exact + @{ Swapchain = $true; SampleEvery = 129 }),
        ($exact + @{ Swapchain = $true; CheckPublished = $true; VerifyOnly = $true }),
        @{ Save = 'a'; MetalManifest = $manifest },
        @{ Save = 'a'; ManifestSha256 = $digest },
        @{ Save = 'a'; ManifestSha256 = ('0' * 64); MetalManifest = $manifest },
        @{ Save = 'a' },
        @{ Save = 'a'; CheckPublished = $true; Msl23 = $true },
        ($exact + @{ Msl23 = $true }),
        ($exact + @{ RetryOptimization = $true }),
        ($exact + @{ CaptureMsl = 'source' })
    )
    foreach ($bad in $invalid) {
        $probe.Sent = @()
        $failed = $false
        try { & $scriptFile @base @bad } catch { $failed = $true }
        Assert-GravityMarkFlag ($failed -and !$probe.Sent.Count) 'Unexpectedly accepted incorrect arguments'
    }
    & $scriptFile @base -Save 'run' -Msl23 -CaptureMsl 'source files'
    Assert-GravityMarkFlag ($probe.Sent -ccontains '--capture-msl' -and
        $probe.Sent -ccontains 'source files') 'Missing capture mode'
    & $scriptFile @base -Msl23 -TimedSlices
    Assert-GravityMarkFlag ($probe.Sent -ccontains 'tests/gravitymark.py' -and
        $probe.Sent -ccontains '--msl23' -and $probe.Sent -ccontains '--timed-slices') 'Legacy flags changed'
    Write-Output "PASS GravityMark PowerShell launcher, window, exact replay, capture, legacy route, validation and $($invalid.Count) rejected combinations"
} finally {
    foreach ($file in ($manifest, $executable)) {
        if (Test-Path -LiteralPath $file -PathType Leaf) { Remove-Item -LiteralPath $file }
    }
    foreach ($subdir in ('probe.app/Contents/MacOS', 'probe.app/Contents', 'probe.app', '.')) {
        $path = [IO.Path]::GetFullPath((Join-Path $root $subdir))
        if ([IO.Directory]::Exists($path)) { [IO.Directory]::Delete($path) }
    }
}
