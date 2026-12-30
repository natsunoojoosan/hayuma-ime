@echo off
cd /d "%~dp0"
where python >nul 2>&1
if errorlevel 1 (py "%~dp0build_v10.py") else (python "%~dp0build_v10.py")
if errorlevel 1 pause
