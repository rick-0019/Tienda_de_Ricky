@echo off
echo ===========================================
echo PANEL DE VENDEDOR - CARGA DE PRODUCTOS
echo ===========================================

cd /d "%~dp0"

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
