@echo off
setlocal
cd /d "%~dp0"

echo [1/4] Generating Airlock icon assets (assets\airlock.ico ^& assets\airlock.png)...
python -m airlock.icon_assets
if errorlevel 1 (
    echo [ERROR] Failed to generate icon assets.
    exit /b 1
)

echo [2/4] Stopping any running Airlock.exe instance...
taskkill /F /IM Airlock.exe >nul 2>&1

echo [3/4] Packaging Airlock.exe via PyInstaller (--onedir --noconsole)...
python -m PyInstaller --noconfirm --clean airlock.spec
if errorlevel 1 (
    echo [ERROR] PyInstaller build failed.
    exit /b 1
)

echo [4/4] Staging restore_network.bat beside dist\Airlock\Airlock.exe...
copy /Y "restore_network.bat" "dist\Airlock\restore_network.bat" >nul

echo.
echo [SUCCESS] Standalone desktop executable built at:
echo   %~dp0dist\Airlock\Airlock.exe
exit /b 0
