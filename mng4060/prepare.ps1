$ErrorActionPreference='Stop'
Push-Location -LiteralPath $PSScriptRoot
try {
    New-Item -ItemType Directory -Force -Path generated,output,play | Out-Null
    $cfg=Get-Content -LiteralPath upstream/totk_smaa_config.h -Raw
    $cfg.Replace('#include <stdatomic.h>','').Replace('_Static_assert','static_assert').Replace('static _Atomic int g_smaa_quality = SMAA_HIGH;','').Replace('(SmaaParams){','SmaaParams{') | Set-Content -LiteralPath 'generated/config.h' -Encoding utf8
    $source=Get-Content -LiteralPath pong/upstream/Renderer.swift -Encoding utf8 -Raw
    $source=$source -replace '(?m)^import (MetalKit|Metal|simd)\r?\n',''
    # Win32 executes the render loop on the UI thread. No dispatch runloop needed.
    $source=$source.Replace('DispatchQueue.main.async { cb?(title) }','cb?(title)')
    ("import Foundation" + [Environment]::NewLine + $source) | Set-Content -LiteralPath generated/Renderer.swift -Encoding utf8
} finally {Pop-Location}
