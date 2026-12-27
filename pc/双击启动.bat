@echo off
chcp 65001 >nul
cd /d "%~dp0"
title mc-chat
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0mc-chat.ps1"
pause
