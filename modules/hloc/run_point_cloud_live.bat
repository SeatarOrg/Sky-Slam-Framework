@echo off
setlocal DisableDelayedExpansion
rem No-argument launches use UAC. Explicit command lines keep their caller's token.
if not "%~1"=="" goto sky_ready
set "SKY_LAUNCHER=%~f0"
"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -NonInteractive -Command "if (([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) { exit 42 }; try { $q = [string][char]34; Start-Process -FilePath ([Environment]::SystemDirectory + '\cmd.exe') -ArgumentList ('/d /s /c ' + $q + $q + $env:SKY_LAUNCHER + $q + $q) -WorkingDirectory (Split-Path -LiteralPath $env:SKY_LAUNCHER) -Verb RunAs -ErrorAction Stop; exit 0 } catch { Write-Warning $_.Exception.Message; exit 1 }"
if not "%errorlevel%"=="42" exit /b %errorlevel%
:sky_ready
set "SKY_LAUNCHER="
pushd "%~dp0" || exit /b 1
if /i "%CONDA_DEFAULT_ENV%"=="hloc-sky" if exist "%CONDA_PREFIX%\python.exe" goto active
where conda >nul 2>nul || goto missing
call conda run --no-capture-output -n hloc-sky python point_cloud_live.pyw
goto done
:active
"%CONDA_PREFIX%\python.exe" point_cloud_live.pyw
:done
set "rc=%errorlevel%"
if not "%rc%"=="0" pause
popd
exit /b %rc%
:missing
echo Conda not found. Run this launcher in an Anaconda or Miniforge Prompt.
echo See docs\conda-deployment.md to create the hloc-sky environment.
pause
popd
exit /b 1
