@echo off
setlocal
cd /d "%~dp0.." || exit /b 1
if not exist ".local\pack" mkdir ".local\pack" || exit /b 2
cd /d ".local\pack" || exit /b 3
set "TEMP=%CD%"
set "TMP=%CD%"
call "C:\Program Files (x86)\Microsoft Visual Studio\2022\BuildTools\VC\Auxiliary\Build\vcvars64.bat" >nul
if errorlevel 1 exit /b 4
cl /nologo /O2 /MT /EHsc /utf-8 /std:c++20 /W4 /WX /DNDEBUG /DWIN32_LEAN_AND_MEAN /DNOMINMAX /DUNICODE /D_UNICODE /LD ..\..\native\framecap\FrameCap.cpp /Fe:FrameCap.dll /link /INCREMENTAL:NO /Brepro /DYNAMICBASE /NXCOMPAT
if errorlevel 1 exit /b 5
python -I -B -c "import hashlib,pathlib; print('FrameCap digest:',hashlib.sha256(pathlib.Path('FrameCap.dll').read_bytes()).hexdigest())"
