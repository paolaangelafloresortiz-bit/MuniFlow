@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    echo Ejecuta INSTALAR.bat primero.
    exit /b 1
)
".venv\Scripts\python.exe" run.py
exit /b %errorlevel%
