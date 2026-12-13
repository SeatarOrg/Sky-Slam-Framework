@echo off
setlocal
if /i "%CONDA_DEFAULT_ENV%"=="sky-capture" if exist "%CONDA_PREFIX%\python.exe" goto run
rem Explorer may not inherit Conda's PATH.
if exist "%USERPROFILE%\.conda\environments.txt" (
    for /f "usebackq delims=" %%E in ("%USERPROFILE%\.conda\environments.txt") do (
        if /i "%%~nxE"=="sky-capture" if exist "%%E\python.exe" (
            set "CONDA_PREFIX=%%E"
            goto run
        )
    )
)
where conda.bat >nul 2>&1
if errorlevel 1 goto missing
call conda.bat activate sky-capture
if errorlevel 1 goto missing

:run
set "PATH=%CONDA_PREFIX%;%CONDA_PREFIX%\Library\bin;%CONDA_PREFIX%\Scripts;%PATH%"
"%CONDA_PREFIX%\python.exe" -B -u "%~dp0preview.py"
if not errorlevel 1 exit /b 0
goto failed

:missing
echo In Anaconda Prompt, run: conda env create -f "%~dp0environment.yml"
:failed
pause
exit /b 1
