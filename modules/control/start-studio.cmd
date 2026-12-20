@echo off
setlocal DisableDelayedExpansion
rem No-argument launches use UAC. Explicit command lines keep their caller's token.
if not "%~1"=="" goto sky_ready
set "SKY_LAUNCHER=%~f0"
"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -NonInteractive -Command "if (([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) { exit 42 }; try { $q = [string][char]34; Start-Process -FilePath ([Environment]::SystemDirectory + '\cmd.exe') -ArgumentList ('/d /s /c ' + $q + $q + $env:SKY_LAUNCHER + $q + $q) -WorkingDirectory (Split-Path -LiteralPath $env:SKY_LAUNCHER) -Verb RunAs -ErrorAction Stop; exit 0 } catch { Write-Warning $_.Exception.Message; exit 1 }"
if not "%errorlevel%"=="42" exit /b %errorlevel%
:sky_ready
set "SKY_LAUNCHER="
set "studio_script=%~dp0aim_curve.py"
set "studio_conda="
if defined CONDA_EXE if exist "%CONDA_EXE%" set "studio_conda=%CONDA_EXE%"
if not defined studio_conda for /f "delims=" %%I in ('where conda.bat 2^>nul') do if not defined studio_conda set "studio_conda=%%I"
if not defined studio_conda for /f "delims=" %%I in ('where conda.exe 2^>nul') do if not defined studio_conda set "studio_conda=%%I"
if not defined studio_conda if exist "D:\Program_Files\Anaconda\condabin\conda.bat" set "studio_conda=D:\Program_Files\Anaconda\condabin\conda.bat"
if defined studio_conda goto run
echo Conda not found. Open an Anaconda Prompt and run this launcher again.
goto failed
:run
if /i "%~1"=="--check" goto check
call "%studio_conda%" run --no-capture-output -n sky-control python -B "%studio_script%"
if errorlevel 1 goto failed
exit /b 0
:check
call "%studio_conda%" run --no-capture-output -n sky-control python -B -c "import sys, tkinter, pyautogui; root = tkinter.Tk(); root.withdraw(); root.update_idletasks(); root.destroy(); print(sys.executable); print('Tk', tkinter.TkVersion); print('PyAutoGUI', pyautogui.__version__)"
exit /b %errorlevel%
:failed
echo Create or update the sky-control environment from an Anaconda Prompt:
echo conda env update -n sky-control -f "%~dp0environment.yml"
if /i "%~1"=="--check" exit /b 1
pause
exit /b 1
