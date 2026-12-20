@echo off
setlocal
cd /d "%~dp0.." || exit /b 1
if not exist ".local\dxgi-pattern" mkdir ".local\dxgi-pattern" || exit /b 2
cd /d ".local\dxgi-pattern" || exit /b 3
set "TEMP=%CD%"
set "TMP=%CD%"
call "C:\Program Files (x86)\Microsoft Visual Studio\2022\BuildTools\VC\Auxiliary\Build\vcvars64.bat" >nul
if errorlevel 1 exit /b 4
fxc /nologo /T vs_5_0 /E vertex /O3 /WX /Fh grid_vs.h /Vn vertexCode ..\..\native\pattern\dxgi_pattern.hlsl
if errorlevel 1 exit /b 5
fxc /nologo /T ps_5_0 /E pixel /O3 /WX /Fh grid_ps.h /Vn pixelCode ..\..\native\pattern\dxgi_pattern.hlsl
if errorlevel 1 exit /b 6
cl /nologo /O2 /MD /EHsc /utf-8 /std:c++20 /W4 /WX /DNDEBUG /DWIN32_LEAN_AND_MEAN /DNOMINMAX /DUNICODE /D_UNICODE /I. /LD ..\..\native\pattern\dxgi_pattern.cpp /Fogrid.obj /Fe:grid.dll /link /INCREMENTAL:NO /Brepro user32.lib d3d11.lib dxgi.lib
if errorlevel 1 exit /b 7
python -I -B -c "import hashlib,pathlib; print('Local test grid digest:',hashlib.sha256(pathlib.Path('grid.dll').read_bytes()).hexdigest())"
