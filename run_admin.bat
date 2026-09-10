@echo off
echo ===========================================
echo INICIANDO PANEL DE CONTROL - TIENDA RUSTICA
echo ===========================================

cd /d "%~dp0"
python -m pip install -r requirements.txt --quiet
start http://127.0.0.1:5005
python admin.py
pause
