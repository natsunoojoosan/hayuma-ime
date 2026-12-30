@echo off
cd /d "%~dp0"
where python >nul 2>&1
if errorlevel 1 (py "%~dp0chaski_brain.py") else (python "%~dp0chaski_brain.py")
pause
