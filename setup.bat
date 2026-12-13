@echo off
setlocal
cd /d "%~dp0" || exit /b 1
where conda.bat >nul 2>&1 || (
    echo Run setup.bat in an Anaconda Prompt.
    exit /b 1
)
call conda.bat env update -n sky-framework -f environment.yml || exit /b 1
call conda.bat env update -n sky-capture -f modules\capture\environment.yml || exit /b 1
call conda.bat env update -n yolo-sky -f modules\yolo\environment.yml || exit /b 1
call conda.bat env update -n sky-control -f modules\control\environment.yml || exit /b 1
call conda.bat run -n sky-framework python -m skyframework.demo || exit /b 1
echo Next: set up hloc-sky and its GPU dependencies using modules\hloc\docs\conda-deployment.md.
