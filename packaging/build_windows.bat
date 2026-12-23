@echo off
setlocal enabledelayedexpansion

cd /d "%~dp0\.."

set "PYTHON_BIN=.venv\Scripts\python.exe"
if not exist "%PYTHON_BIN%" (
    set "PYTHON_BIN=python"
)

echo ==^> 1/3 Cleaning previous build artifacts...
if exist build rmdir /s /q build
if exist dist\Crate rmdir /s /q dist\Crate
if exist dist\Crate-Windows.zip del /f /q dist\Crate-Windows.zip

echo ==^> 2/3 Building Crate.exe with PyInstaller...
"%PYTHON_BIN%" -m PyInstaller --noconfirm --clean packaging\crate.spec
if errorlevel 1 (
    echo ERROR: PyInstaller build failed.
    exit /b 1
)

echo ==^> 3/3 Creating portable ZIP package (dist\Crate-Windows.zip)...
powershell -NoProfile -Command "Compress-Archive -Path 'dist\Crate' -DestinationPath 'dist\Crate-Windows.zip' -Force"
if errorlevel 1 (
    echo WARNING: Failed to create ZIP automatically; you can still zip dist\Crate manually.
    exit /b 0
)

echo.
echo Build complete!
echo   Executable folder : dist\Crate\Crate.exe
echo   Release archive   : dist\Crate-Windows.zip
endlocal
