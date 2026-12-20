@echo off
setlocal DisableDelayedExpansion
rem No-argument launches use UAC. Explicit command lines keep their caller's token.
if not "%~1"=="" goto sky_ready
set "SKY_LAUNCHER=%~f0"
"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -NonInteractive -Command "if (([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) { exit 42 }; try { $q = [string][char]34; Start-Process -FilePath ([Environment]::SystemDirectory + '\cmd.exe') -ArgumentList ('/d /s /c ' + $q + $q + $env:SKY_LAUNCHER + $q + $q) -WorkingDirectory (Split-Path -LiteralPath $env:SKY_LAUNCHER) -Verb RunAs -ErrorAction Stop; exit 0 } catch { Write-Warning $_.Exception.Message; exit 1 }"
if not "%errorlevel%"=="42" exit /b %errorlevel%
:sky_ready
set "SKY_LAUNCHER="
if /i "%CONDA_DEFAULT_ENV%"=="yolo-sky" goto run
where conda.bat >nul 2>&1
if not errorlevel 1 (
    call conda.bat activate yolo-sky
    if errorlevel 1 goto failed
    goto run
)
rem Explorer may not inherit Conda's PATH. Look up the registered environment.
if exist "%USERPROFILE%\.conda\environments.txt" (
    for /f "usebackq delims=" %%E in ("%USERPROFILE%\.conda\environments.txt") do (
        if /i "%%~nxE"=="yolo-sky" if exist "%%E\python.exe" (
            set "CONDA_PREFIX=%%E"
            goto run
        )
    )
)
echo Cannot find yolo-sky. Run conda env create -f environment.yml in Anaconda Prompt.
goto failed

:run
set "PATH=%CONDA_PREFIX%;%CONDA_PREFIX%\Library\bin;%CONDA_PREFIX%\Scripts;%PATH%"
"%CONDA_PREFIX%\python.exe" -B "%~dp0test\realtime.py" %*
if not errorlevel 1 exit /b 0

:failed
echo Failed to start or run Sky-Yolo. See the error above.
pause
exit /b 1
