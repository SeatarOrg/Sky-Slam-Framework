@echo off
setlocal
set "configuration=Release"
if /i "%~1"=="Debug" set "configuration=Debug"
if /i not "%~1"=="" if /i not "%~1"=="%configuration%" (
    echo Usage: build.cmd [Debug^|Release]
    exit /b 2
)
pushd "%~dp0" || exit /b 1
set "builder="
set "finder=%ProgramFiles(x86)%\Microsoft Visual Studio\Installer\vswhere.exe"
if exist "%finder%" for /f "delims=" %%i in ('"%finder%" -latest -products * -requires Microsoft.Component.MSBuild -find MSBuild\**\Bin\MSBuild.exe') do if not defined builder set "builder=%%i"
if not defined builder for %%i in (MSBuild.exe) do set "builder=%%~$PATH:i"
if not defined builder (
    echo Install Visual Studio Build Tools with the .NET desktop workload and .NET Framework 4.8 targeting pack.
    popd
    exit /b 1
)
echo Building %configuration% with "%builder%"
"%builder%" Zhuiguang.sln /nologo /verbosity:minimal /p:Configuration=%configuration% /p:Platform="Any CPU"
set "result=%errorlevel%"
popd
exit /b %result%
