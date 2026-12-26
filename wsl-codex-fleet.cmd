@echo off
setlocal
python -B "%~dp0bridge.py" %*
exit /b %errorlevel%
