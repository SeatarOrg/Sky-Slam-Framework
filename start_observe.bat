@echo off
cd /d "%~dp0"
call conda run --no-capture-output -n sky-capture python -u tools\live.py %*
pause
