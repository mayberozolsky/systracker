@echo off
rem Launches systracker as administrator (needed for CPU temperature).
net session >nul 2>&1
if %errorlevel% neq 0 (
    powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
    exit /b
)
title systracker
"%~dp0.venv\Scripts\python.exe" "%~dp0systracker.py"
