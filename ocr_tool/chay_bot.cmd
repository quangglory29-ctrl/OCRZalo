@echo off
title Zalo OCR - Ctrl+C de dung
setlocal DisableDelayedExpansion

cd /d "%~dp0" || exit /b 1
if not exist ".venv\Scripts\python.exe" (
    echo Khong tim thay Python trong .venv\Scripts.
    pause
    exit /b 1
)

".venv\Scripts\python.exe" -X utf8 -u scan_server.py --open-browser
if errorlevel 1 pause
