@echo off
rem Double-click to install or update the Arthur desktop app (ADR-0013). Safe to run again.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0setup-arthur-desktop.ps1" %*
pause
