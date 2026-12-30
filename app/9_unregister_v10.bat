@echo off
cd /d "%~dp0"
net session >nul 2>&1
if errorlevel 1 (powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs" & exit /b)
if exist "%~dp0chaski_v10_tsf.dll" "%SystemRoot%\System32\regsvr32.exe" /u /s "%~dp0chaski_v10_tsf.dll"
if exist "%~dp0chaski_v10_tsf_x86.dll" "%SystemRoot%\SysWOW64\regsvr32.exe" /u /s "%~dp0chaski_v10_tsf_x86.dll"
echo Unregistered Chaski v10.
pause
