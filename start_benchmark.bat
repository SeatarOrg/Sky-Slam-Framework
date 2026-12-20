@echo off
setlocal DisableDelayedExpansion
rem No-argument launches use UAC. Explicit command lines keep their caller's token.
if not "%~1"=="" goto sky_ready
set "SKY_LAUNCHER=%~f0"
"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -NonInteractive -Command "if (([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) { exit 42 }; try { $q = [string][char]34; Start-Process -FilePath ([Environment]::SystemDirectory + '\cmd.exe') -ArgumentList ('/d /s /c ' + $q + $q + $env:SKY_LAUNCHER + $q + $q) -WorkingDirectory (Split-Path -LiteralPath $env:SKY_LAUNCHER) -Verb RunAs -ErrorAction Stop; exit 0 } catch { Write-Warning $_.Exception.Message; exit 1 }"
if not "%errorlevel%"=="42" exit /b %errorlevel%
:sky_ready
set "SKY_LAUNCHER="
cd /d "%~dp0"
call conda run --no-capture-output -n sky-capture python -X utf8 -u tests\benchmark.py %*
set "benchmark_exit=%errorlevel%"
pause
exit /b %benchmark_exit%
