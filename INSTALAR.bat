@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    echo Falta el entorno virtual .venv con Python 3.12.
    exit /b 1
)
".venv\Scripts\python.exe" -c "import sys; sys.exit(sys.version_info[:2] != (3, 12))" || exit /b 1
".venv\Scripts\python.exe" -m pip install -r requirements.txt || exit /b 1
".venv\Scripts\python.exe" run.py --setup-env || exit /b 1
".venv\Scripts\python.exe" -m flask --app run init-db || exit /b 1
