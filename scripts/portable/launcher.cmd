@echo off
setlocal
cd /d "%~dp0..\.." || exit /b 1
if not "%GITHUB_ACTIONS%"=="true" exit /b 2
set "vswhere=%ProgramFiles(x86)%\Microsoft Visual Studio\Installer\vswhere.exe"
for /f "usebackq tokens=*" %%i in (`"%vswhere%" -latest -products * -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath`) do set "VSTOOLS=%%i"
if not defined VSTOOLS exit /b 3
call "%VSTOOLS%\VC\Auxiliary\Build\vcvars64.bat" || exit /b 4
cd /d "%~dp0..\..\.local\pack" || exit /b 5
rc /nologo /i . /fo FrameKite.res ..\..\native\launcher\FrameKite.rc || exit /b 6
cl /nologo /std:c++20 /EHsc /O2 /MT /utf-8 /W4 /WX /DUNICODE /D_UNICODE /DNDEBUG ..\..\native\launcher\FrameKite.cpp FrameKite.res /Fe:FrameKite.exe /link /SUBSYSTEM:WINDOWS /Brepro /INCREMENTAL:NO /DYNAMICBASE /NXCOMPAT user32.lib
exit /b %errorlevel%
