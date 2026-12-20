@echo off
setlocal
cd /d "%~dp0.." || exit /b 1
if not exist ".local\guard-probe" mkdir ".local\guard-probe" || exit /b 2
cd /d ".local\guard-probe" || exit /b 3
set "TEMP=%CD%"
set "TMP=%CD%"
call "C:\Program Files (x86)\Microsoft Visual Studio\2022\BuildTools\VC\Auxiliary\Build\vcvars64.bat" >nul
if errorlevel 1 exit /b 4
fxc /nologo /T cs_5_0 /E main /O3 /WX /Fh motion_shader.h /Vn g_motion_shader ..\..\native\motion\motion_sensor.hlsl
if errorlevel 1 exit /b 5
cl /nologo /O2 /MD /EHsc /utf-8 /std:c++20 /W4 /DNDEBUG /DWIN32_LEAN_AND_MEAN /DNOMINMAX /DUNICODE /D_UNICODE /I. /LD ..\..\native\motion\motion_sensor.cpp /Fomotion_sensor.obj /Fe:motion_sensor.dll /link /INCREMENTAL:NO /Brepro user32.lib d3d11.lib dxgi.lib windowsapp.lib
if errorlevel 1 exit /b 6
python -I -B -c "import hashlib,pathlib; print('Verify the built component against the pinned local digest:',hashlib.sha256(pathlib.Path('motion_sensor.dll').read_bytes()).hexdigest())"
