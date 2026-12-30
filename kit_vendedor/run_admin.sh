#!/usr/bin/env bash
echo "==========================================="
echo "PANEL DE VENDEDOR - CARGA DE PRODUCTOS"
echo "==========================================="

cd "$(dirname "$0")" || exit 1

if ! command -v python3 >/dev/null 2>&1; then
    echo ""
    echo "[ERROR] No se encontro Python 3 instalado."
    echo "En Ubuntu/Debian instalalo con: sudo apt install python3 python3-venv python3-pip"
    echo "En Mac descargalo de: https://www.python.org/downloads/"
    exit 1
fi

# Crear entorno virtual local para evitar conflictos con el Python del sistema (PEP 668)
if [ ! -d ".venv" ]; then
    echo "Preparando entorno local por primera vez..."
    python3 -m venv .venv || {
        echo "[ERROR] Falta python3-venv. Instalalo con: sudo apt install python3-venv"
        exit 1
    }
fi

source .venv/bin/activate
python actualizar.py
pip install -r requirements.txt --quiet

# Abrir el navegador automaticamente si existe xdg-open (Linux) u open (Mac)
if command -v xdg-open >/dev/null 2>&1; then
    (sleep 2 && xdg-open http://127.0.0.1:5006 >/dev/null 2>&1) &
elif command -v open >/dev/null 2>&1; then
    (sleep 2 && open http://127.0.0.1:5006 >/dev/null 2>&1) &
fi

python admin.py
