@echo off
setlocal
pushd "%~dp0"
set PYTHONUTF8=1
python -u darwin\world_probe.py --seed 1207954218 --window %*
set "rc=%ERRORLEVEL%"
popd
exit /b %rc%
