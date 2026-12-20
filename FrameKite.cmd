@echo off
setlocal
cd /d "%~dp0"
title FrameKite
if "%~1"=="" (
    start "" pythonw.exe -I -B "%~dp0FrameKite.pyw"
    exit /b
)
python.exe -I -B -X utf8 "%~dp0framekite\game\genshin_mfg.py" %*
if errorlevel 1 pause
