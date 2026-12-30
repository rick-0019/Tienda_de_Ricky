import os
import json
import urllib.request
import urllib.error

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
LOCAL_VERSION_FILE = os.path.join(BASE_DIR, 'version.json')
CONFIG_FILE = os.path.join(BASE_DIR, 'config_vendedor.json')

DEFAULT_UPDATE_BASE = "https://raw.githubusercontent.com/rick-0019/Tienda_de_Ricky/main/kit_vendedor"

# Archivos protegidos que NUNCA se sobrescriben
PROTECTED_FILES = {
    'productos.json',
    'categorias.json',
    'config_vendedor.json',
    '.synced_images.json',
    '.last_publish.json',
}


def get_update_base():
    if os.path.exists(CONFIG_FILE):
        try:
            with open(CONFIG_FILE, 'r', encoding='utf-8') as f:
                cfg = json.load(f)
                custom = (cfg.get('update_base_url') or '').strip().rstrip('/')
                if custom:
                    return custom
        except Exception:
            pass
    return DEFAULT_UPDATE_BASE


def read_local_version():
    if not os.path.exists(LOCAL_VERSION_FILE):
        return "0.0.0"
    try:
        with open(LOCAL_VERSION_FILE, 'r', encoding='utf-8') as f:
            return str(json.load(f).get('version', '0.0.0')).strip()
    except Exception:
        return "0.0.0"


def fetch_bytes(url, timeout=6):
    req = urllib.request.Request(url, headers={"User-Agent": "TiendaRusticaUpdater/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def parse_version(v):
    try:
        return tuple(int(x) for x in str(v).strip().split('.'))
    except Exception:
        return (0,)


def main():
    base_url = get_update_base()
    local_ver = read_local_version()

    try:
        remote_raw = fetch_bytes(f"{base_url}/version.json", timeout=5)
        remote_info = json.loads(remote_raw.decode('utf-8'))
    except Exception:
        # Sin conexión o aún no subido: continuar sin trabar el inicio
        return

    remote_ver = str(remote_info.get('version', '')).strip()
    if not remote_ver or parse_version(remote_ver) <= parse_version(local_ver):
        return

    archivos = remote_info.get('archivos') or []
    print(f"Actualizando panel de vendedor ({local_ver} -> {remote_ver})...")

    downloaded = []
    for rel_path in archivos:
        norm = rel_path.replace('\\', '/').lstrip('/')
        if not norm or '..' in norm or os.path.basename(norm) in PROTECTED_FILES or norm.startswith('imagenes/'):
            continue
        try:
            content = fetch_bytes(f"{base_url}/{norm}", timeout=10)
            downloaded.append((norm, content))
        except Exception as e:
            print(f"No se pudo descargar {norm} ({e}). Se mantiene la version actual.")
            return

    for norm, content in downloaded:
        target_path = os.path.join(BASE_DIR, *norm.split('/'))
        os.makedirs(os.path.dirname(target_path), exist_ok=True)
        with open(target_path, 'wb') as f:
            f.write(content)

    with open(LOCAL_VERSION_FILE, 'wb') as f:
        f.write(remote_raw)

    print(f"Panel actualizado a la version {remote_ver}.")


if __name__ == '__main__':
    main()
