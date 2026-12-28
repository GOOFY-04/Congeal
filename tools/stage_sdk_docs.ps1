# Stage the SDK guide and notices without distributing the source site's demo assets.
$ErrorActionPreference = 'Stop'
Push-Location (Split-Path -Parent $PSScriptRoot)
try {
    New-Item -ItemType Directory -Path 'dist/licenses', 'dist/docs/media' -Force | Out-Null
    $files = @(
        'LICENSE', 'THIRD_PARTY.md', 'Cargo.lock', 'docs/SDK.md',
        'docs/media/FAITHFUL-LICENSE.txt', 'docs/media/PEBBLE-LICENSE.txt',
        'licenses/LICENSE', 'licenses/LICENSE-GPL-2.0',
        'licenses/LICENSE-GPL-3.0', 'licenses/LICENSE-LGPL-3.0'
    )
    $files += Get-ChildItem -LiteralPath 'licenses' -File | ForEach-Object { "licenses/$($_.Name)" }
    foreach ($file in ($files | Sort-Object -Unique)) {
        Copy-Item -LiteralPath $file -Destination "dist/$file" -Force
    }

    # Both the repository and the SDK keep docs/SDK.md at the same relative depth.
    @'
# Congeal SDK for Windows x64

Read the [SDK guide](docs/SDK.md) for the Studio example, CMake and the existing `ReverseMolten` package names. The [source repository](https://github.com/GOOFY-04/Congeal) also contains the experimental ARM64 runtime.

Congeal's original code uses the [MIT License](LICENSE), except for the AIR, translator and runtime patches. The backend DLL incorporates metal2vulkan with these modifications under [LGPL-3.0-or-later](licenses/LICENSE-LGPL-3.0). See the [third-party notices](THIRD_PARTY.md) and the [distribution checklist](docs/SDK.md#preparing-a-release) before sharing a binary build.
'@ | Set-Content -LiteralPath 'dist/README.md' -Encoding utf8
} finally {
    Pop-Location
}
