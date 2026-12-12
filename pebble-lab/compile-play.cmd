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
if not defined SQLITE_ROOT set "SQLITE_ROOT=%USERPROFILE%\anaconda3\Library"
set "PATH=%SQLITE_ROOT%\bin;%PATH%"
python official.py || exit /b 1
python swift\prepare.py || exit /b 1
python swift\world.py --interactive || exit /b 1
set "MODE=-Onone"
set "APP=play"
if "%~1"=="release" (
  set "MODE=-O"
  set "APP=play-release"
)
swift-frontend -frontend -sdk "%SDKROOT%" -resource-dir "%SDKROOT%\usr\lib\swift" -Xcc -I -Xcc "%ROOT%\Toolchains\5.10.1+Asserts\usr\lib\clang\16.0.0\include" -Xcc -D__MM_MALLOC_H -target x86_64-unknown-windows-msvc -module-name PebbleLive -swift-version 5 -I build\world -c %MODE% -o build\%APP%.obj -filelist build\world-sources.txt >out\%APP%-compile.log 2>&1 || exit /b 1
(echo LIBRARY LabGraphics.dll&echo EXPORTS&echo lab_start&echo lab_input&echo lab_draw&echo lab_mesh&echo lab_end)>build\LabGraphics.def
lib /nologo /MACHINE:X64 /DEF:build\LabGraphics.def /OUT:build\LabGraphics.lib || exit /b 1
link /nologo /SUBSYSTEM:CONSOLE /STACK:33554432 /OUT:build\%APP%.exe /LIBPATH:"%SWLIB%" build\%APP%.obj build\LabGraphics.lib "%SWLIB%\swiftrt.obj" "%SQLITE_ROOT%\lib\sqlite3.lib" msvcrt.lib /NODEFAULTLIB:libcmt.lib >out\%APP%-link.log 2>&1 || exit /b 1
copy /y "%SQLITE_ROOT%\bin\sqlite3.dll" build\ >nul || exit /b 1
exit /b 0
