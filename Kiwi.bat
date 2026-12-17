@echo off
setlocal
cd /d "%~dp0"

if not exist ".env" copy /y ".env.example" ".env" >nul

if not exist ".venv\.kiwi-ready-3" (
    echo Setting Kiwi up. This happens once and takes a few minutes...
    where python >nul 2>nul || (echo Python 3.11 or newer is needed: https://www.python.org/downloads/ & pause & exit /b 1)
    if not exist ".venv\Scripts\python.exe" python -m venv .venv || (pause & exit /b 1)
    ".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -e ".[voice]" || (echo Setup failed. See the messages above. & pause & exit /b 1)
    echo ok> ".venv\.kiwi-ready-3"
)

start "" ".venv\Scripts\pythonw.exe" -m kiwi %*
