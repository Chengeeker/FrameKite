@echo off
setlocal
cd /d "%~dp0.." || exit /b 1
if not exist ".local\gametools-build" mkdir ".local\gametools-build" || exit /b 2
set "vswhere=%ProgramFiles(x86)%\Microsoft Visual Studio\Installer\vswhere.exe"
for /f "usebackq tokens=*" %%i in (`"%vswhere%" -latest -products * -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath`) do set "VSTOOLS=%%i"
if not defined VSTOOLS exit /b 3
call "%VSTOOLS%\VC\Auxiliary\Build\vcvars64.bat" >nul || exit /b 4
set "SRC=%CD%\native\gametools"
cd /d "%~dp0..\.local\gametools-build" || exit /b 5
set "TEMP=%CD%"
set "TMP=%CD%"
rem --- MinHook (BSD-2-Clause), built from source instead of a prebuilt .lib ---
cl /nologo /c /TC /O2 /MT /utf-8 /W3 /DNDEBUG /I"%SRC%\MinHook" /I"%SRC%\MinHook\src" "%SRC%\MinHook\src\buffer.c" "%SRC%\MinHook\src\hook.c" "%SRC%\MinHook\src\trampoline.c" "%SRC%\MinHook\src\hde\hde32.c" "%SRC%\MinHook\src\hde\hde64.c" || exit /b 6
rem --- Game tools (AGPL-3.0, see native/gametools/LICENSE-AGPL-3.0.txt) ---
cl /nologo /c /std:c++20 /O2 /MT /EHsc /utf-8 /W3 /DNDEBUG /D_CRT_SECURE_NO_WARNINGS /I"%SRC%" /I"%SRC%\MinHook" /I"%SRC%\MinHook\src" ^
 "%SRC%\Config\Config.cpp" "%SRC%\Core\Hooks.cpp" "%SRC%\Core\SharedState.cpp" "%SRC%\Core\FrameKiteEntry.cpp" ^
 "%SRC%\Patterns\Patterns.cpp" "%SRC%\Scanner\Scanner.cpp" "%SRC%\AntiCensor\AntiCensor.cpp" "%SRC%\Automation\Automation.cpp" ^
 "%SRC%\Camera\Camera.cpp" "%SRC%\CameraCollision\CameraCollision.cpp" "%SRC%\CameraDistance\CameraDistance.cpp" ^
 "%SRC%\CameraOffset\CameraOffset.cpp" "%SRC%\CameraTweaks\CameraTweaks.cpp" "%SRC%\DomainMap\DomainMap.cpp" ^
 "%SRC%\FreeCamera\FreeCamera.cpp" "%SRC%\HideUI\HideUI.cpp" "%SRC%\PaimonFollow\PaimonFollow.cpp" ^
 "%SRC%\RainbowDamage\RainbowDamage.cpp" "%SRC%\ResinChoices\ResinChoices.cpp" "%SRC%\UnderwaterMask\UnderwaterMask.cpp" ^
 "%SRC%\Visual\Visual.cpp" || exit /b 7
ml64 /nologo /c /Fo"AssetRegion.obj" "%SRC%\AntiCensor\AssetRegion.asm" || exit /b 8
cl /nologo /LD *.obj /Fe:FrameKiteGameTools.dll /link /INCREMENTAL:NO /Brepro /DYNAMICBASE /NXCOMPAT /DEBUG:NONE user32.lib gdi32.lib psapi.lib windowscodecs.lib d3d11.lib advapi32.lib ole32.lib || exit /b 9
if not exist FrameKiteGameTools.dll exit /b 10
copy /y FrameKiteGameTools.dll "%~dp0..\.local\pack\FrameKiteGameTools.dll" >nul || exit /b 11
python -I -B -c "import hashlib,pathlib; print('GameTools digest:',hashlib.sha256(pathlib.Path('FrameKiteGameTools.dll').read_bytes()).hexdigest())"
exit /b %errorlevel%
