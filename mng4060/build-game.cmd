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
pwsh -NoProfile -File prepare.ps1 || exit /b 1
swift-frontend -frontend -c -sdk "%SDKROOT%" -resource-dir "%SDKROOT%\usr\lib\swift" -Xcc -I -Xcc "%ROOT%\Toolchains\5.10.1+Asserts\usr\lib\clang\16.0.0\include" -Xcc -D__MM_MALLOC_H -target x86_64-unknown-windows-msvc -parse-as-library -module-name Pong -O -o generated\Game.obj pong\upstream\GameState.swift pong\upstream\ShaderSource.swift -I pong generated\Renderer.swift pong\Bridge.swift || exit /b 1
if /I "%~1"=="swift" exit /b 0
cl /nologo /std:c++20 /MD /O2 /EHsc /utf-8 /I..\dist\include pong\Host.cpp /Fogenerated\Host.obj /Feplay\PongMetal.exe /link /LIBPATH:..\dist\lib /LIBPATH:"%SWLIB%" generated\Game.obj "%SWLIB%\swiftrt.obj" ReverseMoltenCpp.lib reverse_molten.lib user32.lib gdi32.lib winmm.lib /SUBSYSTEM:WINDOWS /ENTRY:mainCRTStartup || exit /b 1
copy /y ..\dist\bin\reverse_molten.dll play\ >nul || exit /b 1
for %%d in (swiftCore swiftCRT swiftWinSDK swiftDispatch Foundation dispatch BlocksRuntime swift_Concurrency swift_StringProcessing swift_RegexParser) do copy /y "%PONG_SWIFT%\%%d.dll" play\ >nul || exit /b 1
exit /b 0
