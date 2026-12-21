@echo off
rem Kaynak koddan calistirma (gelistiriciler icin). Kullanim: start.bat  veya  start.bat --demo
cd /d "%~dp0"
set "PIP_CACHE_DIR=%CD%\.cache\pip"
set "PYTHONPYCACHEPREFIX=%CD%\.cache\pycache"
if not exist ".venv\Scripts\python.exe" (
  echo Sanal ortam kuruluyor...
  py -3 -m venv .venv || exit /b 1
  ".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -r requirements.txt || exit /b 1
)
".venv\Scripts\python.exe" -m sponsormail %*
