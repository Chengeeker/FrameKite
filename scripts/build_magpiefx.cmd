@echo off
setlocal
cd /d "%~dp0.." || exit /b 1
if not exist ".local\pack" mkdir ".local\pack" || exit /b 2
if not exist ".local\magpiefx-build" mkdir ".local\magpiefx-build" || exit /b 2
set "vswhere=%ProgramFiles(x86)%\Microsoft Visual Studio\Installer\vswhere.exe"
for /f "usebackq tokens=*" %%i in (`"%vswhere%" -latest -products * -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath`) do set "VSTOOLS=%%i"
if not defined VSTOOLS exit /b 3
call "%VSTOOLS%\VC\Auxiliary\Build\vcvars64.bat" >nul || exit /b 4
set "SRC=%CD%\native\magpiefx\magpiefx_runtime.cpp"
cd /d "%~dp0..\.local\magpiefx-build" || exit /b 5
set "TEMP=%CD%"
set "TMP=%CD%"
cl /nologo /std:c++20 /O2 /MT /EHsc /utf-8 /W3 /DNDEBUG /DWIN32_LEAN_AND_MEAN /DNOMINMAX /LD "%SRC%" /Fe:MagpieFxRuntime.dll /link /INCREMENTAL:NO /Brepro /DYNAMICBASE /NXCOMPAT /DEBUG:NONE d3d11.lib dxgi.lib d3dcompiler.lib user32.lib || exit /b 6
if not exist MagpieFxRuntime.dll exit /b 7
copy /y MagpieFxRuntime.dll "%~dp0..\.local\pack\MagpieFxRuntime.dll" >nul || exit /b 8
python -I -B -c "import hashlib,pathlib; print('MagpieFxRuntime digest:',hashlib.sha256(pathlib.Path('MagpieFxRuntime.dll').read_bytes()).hexdigest())"
exit /b %errorlevel%
