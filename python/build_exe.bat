@echo off
cd /d "%~dp0"
echo === Onderdelen installeren/bijwerken ===
python -m pip install --upgrade pip pyinstaller -r requirements.txt
if errorlevel 1 (
    echo.
    echo Python of pip niet gevonden. Installeer Python 3.12 of 3.13 via python.org en vink "Add python.exe to PATH" aan.
    pause
    exit /b 1
)
echo.
if exist "dist\AudioShareUploader.exe" (
    del "dist\AudioShareUploader.exe" 2>nul
    if exist "dist\AudioShareUploader.exe" (
        echo De vorige AudioShareUploader.exe in dist draait nog.
        echo Sluit hem af: rechtsklik op het icoon bij de klok - Afsluiten
        echo ^(of Taakbeheer - AudioShareUploader.exe - Taak beeindigen^) en start dit bestand opnieuw.
        pause
        exit /b 1
    )
)
echo === Exe bouwen ===
python -m PyInstaller --onefile --windowed --clean --noconfirm --name AudioShareUploader --icon app.ico --add-data "app.ico;." --hidden-import pystray._win32 --collect-all _sounddevice_data --collect-all _soundfile_data AudioShareUploader.py
if errorlevel 1 (
    echo.
    echo Bouwen mislukt, zie de melding hierboven.
    pause
    exit /b 1
)
echo.
echo Klaar! De exe staat in: %~dp0dist\AudioShareUploader.exe
explorer "%~dp0dist"
pause
