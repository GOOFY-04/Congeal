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
python swift\probe.py || exit /b 1
swift-frontend -frontend -sdk "%SDKROOT%" -resource-dir "%SDKROOT%\usr\lib\swift" -Xcc -I -Xcc "%ROOT%\Toolchains\5.10.1+Asserts\usr\lib\clang\16.0.0\include" -Xcc -D__MM_MALLOC_H -target x86_64-unknown-windows-msvc -emit-ir -O -parse-as-library -module-name Guest -o build\Guest.ll build\Guest.swift || exit /b 1
swift-frontend -frontend -sdk "%SDKROOT%" -resource-dir "%SDKROOT%\usr\lib\swift" -Xcc -I -Xcc "%ROOT%\Toolchains\5.10.1+Asserts\usr\lib\clang\16.0.0\include" -Xcc -D__MM_MALLOC_H -target x86_64-unknown-windows-msvc -c -O -parse-as-library -module-name Sky -o build\Sky.obj build\Guest.swift build\Cloud.swift || exit /b 1
link /nologo /DLL /OUT:build\Sky.dll /LIBPATH:"%SWLIB%" build\Sky.obj "%SWLIB%\swiftrt.obj" msvcrt.lib /NODEFAULTLIB:libcmt.lib || exit /b 1
for %%d in (swiftCore swiftCRT swiftWinSDK swiftDispatch Foundation dispatch BlocksRuntime swift_Concurrency swift_StringProcessing swift_RegexParser swiftSwiftOnoneSupport) do copy /y "%PONG_SWIFT%\%%d.dll" build\ >nul || exit /b 1
copy /y ..\dist\bin\reverse_molten.dll build\ >nul
exit /b 0
