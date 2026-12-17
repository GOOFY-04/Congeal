# Optional build for x86-64-v3 hosts. Use the same Unicorn sources as the Python bindings.
# Output stays separate from both the wheel and the Windows SDK.
[CmdletBinding()]
param([ValidateRange(1,32)][int]$Jobs = 4, [switch]$Vectors, [switch]$ValidateOnly)
$ErrorActionPreference = 'Stop'
$oldPath = $env:PATH
$oldPkgConfig = $env:PKG_CONFIG
Push-Location (Split-Path -Parent $PSScriptRoot)
try {
    $gitTools = Join-Path $env:ProgramFiles 'Git/usr/bin'
    if (Test-Path -LiteralPath (Join-Path $gitTools 'sh.exe')) {
        $env:PATH += ';' + $gitTools
    }
    foreach ($program in 'tar.exe','curl.exe','cmake.exe','ninja.exe','gcc.exe','sh.exe','python.exe') {
        Get-Command $program -CommandType Application -ErrorAction Stop | Out-Null
    }
    if ((gcc.exe -dumpmachine) -ne 'x86_64-w64-mingw32') {
        throw 'Expected 64-bit MinGW GCC'
    }

    $dir = 'target/guest-engine'
    $archive = "$dir/unicorn-2.1.4.tar.gz"
    $sha = '00567a70e323f749b419cd86bee4f9115beab7ebba32194581c090cbb7c59cff'
    $url = 'https://files.pythonhosted.org/packages/b2/1b/b4248aa8422e86de690cf8e85cf8feae4c33405a097d1ebe71570bdaa6f5/unicorn-2.1.4.tar.gz'
    New-Item -ItemType Directory -Path $dir -Force | Out-Null
    if (!(Test-Path -LiteralPath $archive)) {
        curl.exe --proto '=https' --proto-redir '=https' -fsSL --retry 3 -o "$archive.part" $url
        if ($LASTEXITCODE -or (Get-FileHash -LiteralPath "$archive.part" -Algorithm SHA256).Hash -ne $sha) {
            throw 'Unicorn download or checksum failed'
        }
        Move-Item -LiteralPath "$archive.part" -Destination $archive
    }
    if ((Get-FileHash -LiteralPath $archive -Algorithm SHA256).Hash -ne $sha) {
        throw 'Unicorn source checksum failed'
    }

    $stage = "$dir/build-$([Guid]::NewGuid().ToString('N').Substring(0,8))"
    New-Item -ItemType Directory -Path $stage | Out-Null
    tar.exe -xzf $archive -C $stage 'unicorn-2.1.4/src'
    if ($LASTEXITCODE) { throw 'Unicorn extraction failed' }
    $destination = "$dir/bin"
    if ($Vectors) {
        python.exe -I -B tools/guest_vectors.py "$stage/unicorn-2.1.4/src"
        if ($LASTEXITCODE) { throw 'Vector setup failed' }
        $destination = "$dir/vectors"
    }
    # Skip optional system packages. Keep IEEE defaults, including explicit
    # contraction control for the translator's soft-float routines.
    $env:PKG_CONFIG = 'false'
    cmake.exe -S "$stage/unicorn-2.1.4/src" -B "$stage/obj" -G Ninja -DCMAKE_BUILD_TYPE=Release `
        '-DCMAKE_POLICY_VERSION_MINIMUM=3.5' -DUNICORN_ARCH=aarch64 -DUNICORN_BUILD_TESTS=OFF `
        -DUNICORN_INSTALL=OFF -DBUILD_SHARED_LIBS=ON '-DCMAKE_C_COMPILER=gcc.exe' `
        '-DCMAKE_C_FLAGS_RELEASE=-O3 -DNDEBUG -march=x86-64-v3 -ffp-contract=off'
    if ($LASTEXITCODE) { throw 'Unicorn configuration failed' }
    cmake.exe --build "$stage/obj" --target unicorn --parallel $Jobs
    if ($LASTEXITCODE) { throw 'Unicorn build failed' }
    New-Item -ItemType Directory -Path "$stage/bin" | Out-Null
    foreach ($name in 'libwinpthread-1.dll', 'libgcc_s_seh-1.dll') {
        $dep = gcc.exe "-print-file-name=$name"
        if ($LASTEXITCODE -or $dep -eq $name) { throw "Missing MinGW dependency $name" }
        Copy-Item -LiteralPath $dep -Destination "$stage/bin/$name"
    }
    Copy-Item -LiteralPath "$stage/obj/libunicorn.dll" -Destination "$stage/bin/unicorn.dll"
    if ($Vectors) {
        gcc.exe -O2 -shared tests/guest_fp_host.c -o "$stage/obj/guest_fp_host.dll"
        if ($LASTEXITCODE) { throw 'Floating-point test helper build failed' }
        python.exe -I -B tests/guest_engine.py --check-host "$stage/bin" "$stage/obj/guest_fp_host.dll"
        if ($LASTEXITCODE) { throw 'Local engine changed host FP state' }
        python.exe -I -B tests/guest_memory.py "$stage/bin"
        if ($LASTEXITCODE) { throw 'Local engine failed memory validation' }
    }
    python.exe -I -B tests/guest_engine.py "$stage/bin"
    if ($LASTEXITCODE) { throw 'Local engine did not match the wheel' }
    if ($ValidateOnly) {
        Write-Output "Validated isolated build in $stage/bin"
        return
    }
    New-Item -ItemType Directory -Path $destination -Force | Out-Null
    Copy-Item -Path "$stage/bin/*.dll" -Destination $destination -Force
    Write-Output 'Optional ARM64 engine validated. To opt in for this PowerShell session run'
    Write-Output ('$env:LIBUNICORN_PATH = (Resolve-Path ' + $destination + ').Path')
} finally {
    $env:PKG_CONFIG = $oldPkgConfig
    $env:PATH = $oldPath
    Pop-Location
}
