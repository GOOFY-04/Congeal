@echo off
setlocal
pushd "%~dp0"
set PYTHONUTF8=1
if not exist "out\arm64-world.sqlite3" (
    echo Missing snapshot. Run run-arm64-world.cmd --save and exit in the world first.
    popd
    exit /b 2
)
python -u darwin\world_probe.py --resume --window %*
set "rc=%ERRORLEVEL%"
popd
exit /b %rc%
