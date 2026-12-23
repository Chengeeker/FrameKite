@echo off
setlocal
cd /d "%~dp0.." || exit /b 1
if not exist ".local\pack" mkdir ".local\pack" || exit /b 2
set "vswhere=%ProgramFiles(x86)%\Microsoft Visual Studio\Installer\vswhere.exe"
for /f "usebackq tokens=*" %%i in (`"%vswhere%" -latest -products * -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath`) do set "VSTOOLS=%%i"
if not defined VSTOOLS exit /b 3
call "%VSTOOLS%\VC\Auxiliary\Build\vcvars64.bat" || exit /b 4
cd /d "%~dp0..\.local\pack" || exit /b 5
set "TEMP=%CD%"
set "TMP=%CD%"
cl /nologo /O2 /MT /EHsc /utf-8 /std:c++20 /W4 /WX /DNDEBUG /DWIN32_LEAN_AND_MEAN /DNOMINMAX /DUNICODE /D_UNICODE /LD ..\..\native\framecap\FrameCap.cpp /Fe:FrameCap.dll /link /INCREMENTAL:NO /Brepro /DYNAMICBASE /NXCOMPAT
if errorlevel 1 exit /b 6
python -I -B -c "import hashlib,pathlib; print('FrameCap digest:',hashlib.sha256(pathlib.Path('FrameCap.dll').read_bytes()).hexdigest())"
exit /b %errorlevel%
