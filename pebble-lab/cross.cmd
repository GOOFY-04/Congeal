@echo off
setlocal
cd /d "%~dp0"
if not defined VSCMD_VER (
  call "C:\Program Files (x86)\Microsoft Visual Studio\2022\BuildTools\VC\Auxiliary\Build\vcvars64.bat" || exit /b 1
)
if not defined PONG_SWIFT set "PONG_SWIFT=%CD%\..\target\mng-swift\swift"
set "ROOT=%PONG_SWIFT%\LocalApp\Programs\Swift"
set "SDKROOT=%ROOT%\Platforms\5.10.1\Windows.platform\Developer\SDKs\Windows.sdk"
set "PATH=%ROOT%\Toolchains\5.10.1+Asserts\usr\bin;%PONG_SWIFT%;%PATH%"
set "SWLIB=%SDKROOT%\usr\lib\swift\windows\x86_64"
python darwin\guest.py || exit /b 1
g++.exe -std=c++20 -O2 -shared -static -I../dist/include darwin/render.cpp -L../dist/lib -lreverse_molten -o build/guest-render.dll || exit /b 1
swift-frontend -frontend -c -target arm64-apple-macosx14.0 -O -o build\PebbleArm.o build\PebbleArm.ll || exit /b 1
set "LLD=%USERPROFILE%\.rustup\toolchains\stable-x86_64-pc-windows-msvc\lib\rustlib\x86_64-pc-windows-msvc\bin\rust-lld.exe"
"%LLD%" -flavor darwin -arch arm64 -platform_version macos 14.0 14.0 -e _main -fixup_chains -undefined dynamic_lookup -o build\PebbleProbe.app\Contents\MacOS\PebbleProbe build\PebbleArm.o || exit /b 1
"%LLD%" -flavor darwin -arch arm64 -platform_version macos 14.0 14.0 -e _main -no_fixup_chains -undefined dynamic_lookup -o build\classic build\PebbleArm.o || exit /b 1
exit /b 0
