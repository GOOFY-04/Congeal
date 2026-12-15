@echo off
setlocal
python.exe -I -B "%~dp0congeal.py" %*
exit /b %errorlevel%
