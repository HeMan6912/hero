@echo off
setlocal
cd /d "%~dp0"

set "PYTHONW_EXE=%~dp0.venv\Scripts\pythonw.exe"
if not exist "%PYTHONW_EXE%" (
    set "PYTHONW_EXE=%~dp0.venv\Scripts\python.exe"
)
if not exist "%PYTHONW_EXE%" (
    set "PYTHONW_EXE=pythonw.exe"
)

start "" "%PYTHONW_EXE%" "%~dp0tools\process_manager.py" toggle
exit /b 0
