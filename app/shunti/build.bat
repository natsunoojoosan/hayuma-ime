@echo off
call "C:\Program Files (x86)\Microsoft Visual Studio\2022\BuildTools\VC\Auxiliary\Build\vcvarsall.bat" x64 >nul
if "%SHUNTI_CPP_SRC%"=="" (
  echo Set SHUNTI_CPP_SRC to the shunti C++ source directory before running build.bat.
  exit /b 1
)
set SRC=%SHUNTI_CPP_SRC%
set OUT=%~dp0
set TMPD=%TEMP%\shunti_build
mkdir "%TMPD%" 2>nul
cd /d "%TMPD%"
cl /nologo /utf-8 /EHsc /O2 /MT /std:c++17 /I"%SRC%" "%OUT%shunti_server.cpp" "%SRC%\engine.cpp" "%SRC%\engine_avx2.cpp" "%SRC%\glide.cpp" "%SRC%\glide_nn.cpp" /Fe:"%OUT%shunti_server.exe" /arch:AVX2
