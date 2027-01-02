@echo off
echo ===========================================
echo CERO COMISION - PANEL DE VENDEDOR
echo ===========================================

cd /d "%~dp0"

if exist "icono.ico" if not exist "desktop.ini" (
    (
        echo [.ShellClassInfo]
        echo IconResource=icono.ico,0
    ) > desktop.ini
    attrib +h +s desktop.ini >nul 2>&1
    attrib +r "." >nul 2>&1
)

python --version >nul 2>&1
if errorlevel 1 (
    echo.
    echo [ERROR] No se encontro Python instalado en esta PC.
    echo Descargalo gratis en: https://www.python.org/downloads/
    echo IMPORTANTE: al instalar, tilda "Add python.exe to PATH".
    echo.
    pause
    exit /b 1
)

python actualizar.py
python -m pip install -r requirements.txt --quiet
start http://127.0.0.1:5006
python admin.py
pause
