@echo off
setlocal
cd /d "%~dp0"

set "PYTHON_EXE=%~dp0.venv\Scripts\python.exe"
if not exist "%PYTHON_EXE%" (
    set "PYTHON_EXE=python.exe"
)

echo [HERO] Cleaning up old instances...
"%PYTHON_EXE%" "%~dp0tools\process_manager.py" cleanup

set "PYTHONW_EXE=%~dp0.venv\Scripts\pythonw.exe"
if not exist "%PYTHONW_EXE%" (
    set "PYTHONW_EXE=%PYTHON_EXE%"
)

set "ARGS=%*"
if "%ARGS%"=="" (
    set "ARGS=--show"
)

echo [HERO] Launching Hero with args: %ARGS%
start "" "%PYTHONW_EXE%" "main.py" %ARGS%
echo [HERO] Hero started successfully in the background.
exit /b 0
