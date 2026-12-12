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
set "PEBBLE_REGOLD="
python official.py || exit /b 1
if "%~1"=="run" goto run
python swift\prepare.py || exit /b 1
set "MODE=-c -Onone -o build\pebsmoke.obj"
if "%~1"=="check" set "MODE=-typecheck"
swift-frontend -frontend -sdk "%SDKROOT%" -resource-dir "%SDKROOT%\usr\lib\swift" -Xcc -I -Xcc "%ROOT%\Toolchains\5.10.1+Asserts\usr\lib\clang\16.0.0\include" -Xcc -D__MM_MALLOC_H -target x86_64-unknown-windows-msvc -module-name PebbleCheck -swift-version 5 -I build\swift %MODE% -filelist build\sources.txt >out\compiler.log 2>&1 || exit /b 1
if "%~1"=="check" exit /b 0
link /nologo /SUBSYSTEM:CONSOLE /STACK:33554432 /OUT:build\pebsmoke.exe /LIBPATH:"%SWLIB%" build\pebsmoke.obj "%SWLIB%\swiftrt.obj" "%SQLITE_ROOT%\lib\sqlite3.lib" msvcrt.lib /NODEFAULTLIB:libcmt.lib >out\link.log 2>&1 || exit /b 1
:run
pushd input\official
..\..\build\pebsmoke.exe >..\..\out\pebsmoke.log 2>&1
exit /b %ERRORLEVEL%
