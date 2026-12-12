@echo off
setlocal
pushd "%~dp0"
set PYTHONUTF8=1
python -u darwin\launch.py --window %*
set "rc=%ERRORLEVEL%"
popd
exit /b %rc%
