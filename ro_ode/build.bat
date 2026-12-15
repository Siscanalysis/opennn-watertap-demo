@echo off
rem Builds ro_ode.exe here, with OpenNN, through the CMake project in this folder. OpenNN must
rem have ODE models (dev at badebab8b or later): set OPENNN_SOURCE_DIR to that source tree, for
rem example C:\opennn_pin\badebab8b. Needs Visual Studio 2022 or later, or its Build Tools, with the
rem "Desktop development with C++" workload, which brings CMake and Ninja. The first build takes
rem about 10 minutes, most of it OpenNN; later builds redo only what changed.
rem
rem   build.bat [--target opennn]
rem
rem BUILD_DIR (default .\build) holds the build; use another one for another OpenNN.

setlocal
set "HERE=%~dp0"
if "%BUILD_DIR%"=="" set "BUILD_DIR=%HERE%build"
if "%OPENNN_SOURCE_DIR%"=="" goto :noopennn

rem In a developer prompt the compiler is already there; otherwise find Visual Studio.
where cl >nul 2>nul
if not errorlevel 1 goto :tools
set "VSWHERE=%ProgramFiles(x86)%\Microsoft Visual Studio\Installer\vswhere.exe"
if not exist "%VSWHERE%" goto :novs
set "VS="
for /f "usebackq delims=" %%I in (`"%VSWHERE%" -latest -products * -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath`) do set "VS=%%I"
if "%VS%"=="" goto :novs
rem Visual Studio's environment script looks for vswhere on PATH.
set "PATH=%PATH%;%ProgramFiles(x86)%\Microsoft Visual Studio\Installer"
call "%VS%\VC\Auxiliary\Build\vcvars64.bat" >nul
if errorlevel 1 goto :novs

:tools
where cmake >nul 2>nul
if errorlevel 1 goto :nocmake
where ninja >nul 2>nul
if errorlevel 1 goto :nocmake

cmake -S "%HERE%." -B "%BUILD_DIR%" -G Ninja -DCMAKE_BUILD_TYPE=Release "-DOPENNN_SOURCE_DIR=%OPENNN_SOURCE_DIR%"
if errorlevel 1 exit /b 1
cmake --build "%BUILD_DIR%" %*
exit /b %ERRORLEVEL%

:noopennn
echo Set OPENNN_SOURCE_DIR to an OpenNN source tree with ODE models (dev at badebab8b or later),
echo for example: set OPENNN_SOURCE_DIR=C:\opennn_pin\badebab8b
exit /b 1

:novs
echo Visual Studio with the C++ compiler was not found. Install Visual Studio 2022 or later, or the
echo Build Tools for Visual Studio, with the "Desktop development with C++" workload; or run this
echo from an "x64 Native Tools Command Prompt".
exit /b 1

:nocmake
echo CMake or Ninja was not found. Add "C++ CMake tools for Windows" to the Visual Studio
echo installation (part of "Desktop development with C++"), or put CMake 3.24+ and Ninja on PATH.
exit /b 1
