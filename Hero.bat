@echo off
setlocal EnableExtensions
cd /d "%~dp0"

set "VENV_DIR=%~dp0.venv"
set "VENV_PY=%VENV_DIR%\Scripts\python.exe"
set "REQ_FILE=%~dp0requirements.txt"

rem --- 1. If .venv is missing, find a working Python 3.10+ and create it ---
if exist "%VENV_PY%" goto :venv_ready

echo [HERO] First-time setup detected. Looking for Python...

set "BASE_PY="
where py >nul 2>nul
if not errorlevel 1 (
    py -3 -c "import sys; raise SystemExit(0 if sys.version_info.major*100+sys.version_info.minor >= 310 else 1)" >nul 2>nul
    if not errorlevel 1 set "BASE_PY=py -3"
)

if not defined BASE_PY (
    where python >nul 2>nul
    if not errorlevel 1 (
        python -c "import sys; raise SystemExit(0 if sys.version_info.major*100+sys.version_info.minor >= 310 else 1)" >nul 2>nul
        if not errorlevel 1 set "BASE_PY=python"
    )
)

if not defined BASE_PY (
    echo.
    echo [HERO ERROR] Python 3.10+ was not found on this computer.
    echo Please install Python 3.11 or 3.12 from https://www.python.org/downloads/
    echo Make sure to check "Add Python to PATH" during installation, then run Hero.bat again.
    echo.
    pause
    exit /b 1
)

echo [HERO] Creating virtual environment .venv...
%BASE_PY% -m venv "%VENV_DIR%"
if errorlevel 1 (
    echo.
    echo [HERO ERROR] Failed to create virtual environment in "%VENV_DIR%".
    echo.
    pause
    exit /b 1
)

:venv_ready

rem --- 2. Install dependencies automatically if core packages are missing ---
"%VENV_PY%" -c "import PyQt6, qasync, keyboard, PIL, psutil, pydantic" >nul 2>nul
if errorlevel 1 (
    if not exist "%REQ_FILE%" (
        echo.
        echo [HERO ERROR] requirements.txt is missing in "%~dp0".
        echo.
        pause
        exit /b 1
    )
    echo.
    echo [HERO] Installing required packages - first-time setup may take a few minutes...
    "%VENV_PY%" -m pip install --disable-pip-version-check -r "%REQ_FILE%"
    if errorlevel 1 (
        echo.
        echo [HERO ERROR] Package installation failed.
        echo Check your internet connection and try running Hero.bat again.
        echo.
        pause
        exit /b 1
    )
    "%VENV_PY%" -c "import PyQt6, qasync, keyboard, PIL, psutil, pydantic" >nul 2>nul
    if errorlevel 1 (
        echo.
        echo [HERO ERROR] Dependencies installed, but core imports still failed.
        echo Please run: "%VENV_PY%" -m pip install -r "%REQ_FILE%"
        echo.
        pause
        exit /b 1
    )
)

rem --- 3. Ensure config.json exists (without overwriting an existing one) ---
if not exist "%~dp0config.json" (
    if exist "%~dp0config.example.json" (
        copy /Y "%~dp0config.example.json" "%~dp0config.json" >nul
        echo [HERO] Created default config.json from config.example.json.
    )
)

rem --- 3b. Automatically add Hero shortcut to Desktop / homescreen if missing ---
powershell -NoProfile -ExecutionPolicy Bypass -Command "$d=[Environment]::GetFolderPath('Desktop'); $lnk=Join-Path $d 'Hero.lnk'; if(-not (Test-Path $lnk)){ $ws=New-Object -ComObject WScript.Shell; $s=$ws.CreateShortcut($lnk); $s.TargetPath='%~dp0Hero.bat'; $s.WorkingDirectory='%~dp0'; $ico='%~dp0assets\hero_icon.ico'; if(Test-Path $ico){ $s.IconLocation=$ico+',0' }; $s.Description='Launch / Toggle Hero AI Desktop Assistant'; $s.Save(); Write-Host '[HERO] Added Hero shortcut to Desktop.' }" >nul 2>nul

rem --- 4. Single ON / OFF toggle (stops Hero if running, starts Hero if stopped) ---
"%VENV_PY%" "%~dp0tools\process_manager.py" toggle %*
if errorlevel 1 (
    echo.
    echo [HERO ERROR] Failed to toggle Hero.
    echo.
    pause
    exit /b 1
)

exit /b 0
