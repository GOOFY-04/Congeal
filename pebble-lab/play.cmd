@echo off
setlocal
cd /d "%~dp0"
set "PEBBLE_LAB_ROOT=%CD%\out\world-test"
set "RM_PIPELINE_CACHE=%CD%\build\pipeline-cache"
if not exist "%RM_PIPELINE_CACHE%" mkdir "%RM_PIPELINE_CACHE%"
if not exist "%PEBBLE_LAB_ROOT%" mkdir "%PEBBLE_LAB_ROOT%"
set "APP=build\play.exe"
if exist "build\play-release.exe" set "APP=build\play-release.exe"
if defined PEBBLE_DEBUG set "APP=build\play.exe"
if "%~1"=="--walk" goto walk
echo Loading PebbleCore. Wait for terrain generation before the window opens.
echo Move WASD, jump Space, drag right mouse to turn, left click to mine, middle click to pick, F to use, Esc to save and quit.
"%APP%" --play
exit /b %ERRORLEVEL%
:walk
"%APP%" --walk >out\walk.log 2>&1 || exit /b 1
for %%i in (0 24 47) do ffmpeg.exe -y -v error -f rawvideo -pix_fmt bgra -s 1280x720 -i out\walk%%i.bgra -frames:v 1 -pix_fmt rgb24 out\walk%%i.png || exit /b 1
exit /b 0
