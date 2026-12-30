@echo off
echo ===========================================
echo PANEL DE VENDEDOR - CARGA DE PRODUCTOS
echo ===========================================

cd /d "%~dp0"
python -m pip install -r requirements.txt --quiet
start http://127.0.0.1:5006
python admin.py
pause
