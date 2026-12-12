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
set "PEBBLE_LAB_ROOT=%CD%\out\world-test"
if not exist "%PEBBLE_LAB_ROOT%" mkdir "%PEBBLE_LAB_ROOT%"
if "%~1"=="run" goto run
python official.py || exit /b 1
python swift\prepare.py || exit /b 1
python swift\world.py || exit /b 1
swift-frontend -frontend -sdk "%SDKROOT%" -resource-dir "%SDKROOT%\usr\lib\swift" -Xcc -I -Xcc "%ROOT%\Toolchains\5.10.1+Asserts\usr\lib\clang\16.0.0\include" -Xcc -D__MM_MALLOC_H -target x86_64-unknown-windows-msvc -module-name PebbleWorld -swift-version 5 -I build\world -c -Onone -o build\world.obj -filelist build\world-sources.txt >out\world-compile.log 2>&1 || exit /b 1
link /nologo /SUBSYSTEM:CONSOLE /STACK:33554432 /OUT:build\world.exe /LIBPATH:"%SWLIB%" build\world.obj "%SWLIB%\swiftrt.obj" "%SQLITE_ROOT%\lib\sqlite3.lib" msvcrt.lib /NODEFAULTLIB:libcmt.lib >out\world-link.log 2>&1 || exit /b 1
:run
build\world.exe >out\world.log 2>&1 || exit /b 1
build\world.exe --reload >>out\world.log 2>&1
exit /b %ERRORLEVEL%
