@echo off
cd /d "%~dp0"
where python >nul 2>&1
if errorlevel 1 (py "%~dp0test_v10_all.py") else (python "%~dp0test_v10_all.py")
pause
