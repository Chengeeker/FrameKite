@echo off
setlocal
cd /d "%~dp0"
title Genshin - DLSS Multi Frame Generation
if "%~1"=="" (
    start "" pythonw.exe -I -B "%~dp0DLSS-G.pyw"
    exit /b
)
python.exe -I -B -X utf8 "%~dp0framekite\game\genshin_mfg.py" %*
if errorlevel 1 pause
