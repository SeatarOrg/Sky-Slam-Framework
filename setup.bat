@echo off
setlocal
cd /d "%~dp0" || exit /b 1
if not exist "modules\" (
    mkdir "modules" || exit /b 1
)
where conda.bat >nul 2>&1 || (
    echo Run setup.bat in an Anaconda Prompt.
    exit /b 1
)
call conda.bat env update -n sky-framework -f environment.yml || exit /b 1
call :setup_module capture sky-capture || exit /b 1
call :setup_module yolo yolo-sky || exit /b 1
call :setup_module control sky-control || exit /b 1
if exist modules\hloc\player_localization\__init__.py (
    call conda.bat run -n sky-framework python -m skyframework.demo || exit /b 1
    echo Next: set up hloc-sky following modules\hloc\docs\conda-deployment.md.
) else (
    echo Skipping demo: install the separate HLoc module in modules\hloc first.
)
exit /b 0

:setup_module
if not exist modules\%1\environment.yml (
    echo Skipping %1: modules\%1\environment.yml is missing.
    exit /b 0
)
call conda.bat env update -n %2 -f modules\%1\environment.yml || exit /b 1
exit /b 0
