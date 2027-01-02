import os
import io
import re
import json
import time
import base64
import hashlib
import threading
import unicodedata
import urllib.request
import urllib.parse
import urllib.error
from flask import Flask, render_template, request, jsonify, redirect, url_for, send_from_directory
from werkzeug.utils import secure_filename
from PIL import Image, ImageOps

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
app = Flask(__name__, template_folder=os.path.join(BASE_DIR, 'templates'))
JSON_FILE = os.path.join(BASE_DIR, 'productos.json')
TAXONOMIA_FILE = os.path.join(BASE_DIR, 'taxonomia.json')
CATS_FILE = os.path.join(BASE_DIR, 'categorias.json')
SUBCATS_FILE = os.path.join(BASE_DIR, 'subcategorias.json')
MARCAS_FILE = os.path.join(BASE_DIR, 'marcas.json')
ESCALAS_FILE = os.path.join(BASE_DIR, 'escalas.json')
CONFIG_FILE = os.path.join(BASE_DIR, 'config_vendedor.json')
STORE_RAW_BASE = "https://raw.githubusercontent.com/rick-0019/Tienda_de_Ricky/main"
PUBLISH_STATE_FILE = os.path.join(BASE_DIR, '.last_publish.json')
IMAGE_DIR = os.path.join(BASE_DIR, 'imagenes')

PUBLISH_COOLDOWN_SECONDS = 60
DEFAULT_MAX_PRODUCTS_PER_VENDOR = 15
MAX_IMAGES_PER_PRODUCT = 6
MAX_IMG_DIMENSION = 1200
MAX_IMG_INPUT_BYTES = 15 * 1024 * 1024  # 15 MB entrada antes de comprimir
WEBP_QUALITY = 82
IMAGE_EXTENSIONS = {'.webp', '.jpg', '.jpeg', '.png', '.gif', '.bmp'}
PROTECTED_IMAGE_FILES = {'.gitkeep'}
PUBLISH_LOCK = threading.Lock()

os.makedirs(IMAGE_DIR, exist_ok=True)


def cleanup_and_sync_images(productos, image_dir):
    """Quita referencias a fotos inexistentes, limita a 6 fotos/producto y borra fotos huérfanas."""
    changed = False
    used = set()
    for p in productos:
        imgs = p.get('imagenes') or []
        valid_imgs = []
        for img in imgs:
            if not img:
                changed = True
                continue
            if os.path.exists(os.path.join(image_dir, img)) and img not in valid_imgs:
                valid_imgs.append(img)
            else:
                changed = True
        if len(valid_imgs) > MAX_IMAGES_PER_PRODUCT:
            valid_imgs = valid_imgs[:MAX_IMAGES_PER_PRODUCT]
            changed = True
        p['imagenes'] = valid_imgs
        used.update(valid_imgs)

    if os.path.isdir(image_dir):
        for fname in os.listdir(image_dir):
            if fname in PROTECTED_IMAGE_FILES or fname in used:
                continue
            ext = os.path.splitext(fname)[1].lower()
            if ext in IMAGE_EXTENSIONS:
                try:
                    os.remove(os.path.join(image_dir, fname))
                except OSError:
                    pass

    return changed


def save_image_as_webp(file_storage, dest_dir, rotate_cw=0):
    """Convierte y redimensiona cualquier imagen subida a WebP optimizado (con rotación opcional)."""
    raw = file_storage.read()
    if not raw or len(raw) > MAX_IMG_INPUT_BYTES:
        return None
    try:
        img = Image.open(io.BytesIO(raw))
        img = ImageOps.exif_transpose(img)
        if rotate_cw in (90, 180, 270):
            img = img.rotate(-rotate_cw, expand=True)
        if img.mode in ('RGBA', 'LA') or (img.mode == 'P' and 'transparency' in img.info):
            img = img.convert('RGBA')
        else:
            img = img.convert('RGB')
        img.thumbnail((MAX_IMG_DIMENSION, MAX_IMG_DIMENSION), Image.Resampling.LANCZOS)

        stem = os.path.splitext(secure_filename(file_storage.filename))[0] or f"img_{int(time.time())}"
        out_name = f"{stem}.webp"
        out_path = os.path.join(dest_dir, out_name)
        if os.path.exists(out_path):
            out_name = f"{stem}_{int(time.time())}.webp"
            out_path = os.path.join(dest_dir, out_name)

        img.save(out_path, format='WEBP', quality=WEBP_QUALITY, method=6)
        return out_name
    except Exception:
        return None


def read_publish_state():
    if not os.path.exists(PUBLISH_STATE_FILE):
        return {"last_ts": 0, "last_hash": ""}
    try:
        with open(PUBLISH_STATE_FILE, 'r', encoding='utf-8') as f:
            return json.load(f)
    except Exception:
        return {"last_ts": 0, "last_hash": ""}


def write_publish_state(ts, catalog_hash):
    with open(PUBLISH_STATE_FILE, 'w', encoding='utf-8') as f:
        json.dump({"last_ts": ts, "last_hash": catalog_hash}, f)


def compute_catalog_hash(productos):
    h = hashlib.sha256()
    h.update(json.dumps(productos, ensure_ascii=False, sort_keys=True).encode('utf-8'))
    seen = set()
    for p in productos:
        for img in (p.get('imagenes') or []):
            if img and img not in seen:
                seen.add(img)
                img_path = os.path.join(IMAGE_DIR, img)
                size = os.path.getsize(img_path) if os.path.exists(img_path) else -1
                h.update(f"|{img}:{size}".encode('utf-8'))
    return h.hexdigest()


def read_config():
    if not os.path.exists(CONFIG_FILE):
        return {}
    with open(CONFIG_FILE, 'r', encoding='utf-8') as f:
        return json.load(f)


def read_json():
    if not os.path.exists(JSON_FILE):
        return []
    with open(JSON_FILE, 'r', encoding='utf-8') as f:
        return json.load(f)


def write_json(data):
    with open(JSON_FILE, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def sort_es(items):
    def key_fn(s):
        norm = unicodedata.normalize('NFKD', str(s or '').strip())
        return ''.join(c for c in norm if not unicodedata.combining(c)).lower()
    return sorted(items, key=key_fn)


def read_categorias():
    default = ["Accesorios PC", "Diecast", "Figuras", "Kits Plásticos", "Libros", "Posters"]
    return sort_es(fetch_official_list('categorias.json', CATS_FILE, default))


def read_subcategorias():
    default = ["Aéreo", "Espacial", "Marítimo", "Terrestre"]
    return sort_es(fetch_official_list('subcategorias.json', SUBCATS_FILE, default))


def write_categorias(data):
    with open(CATS_FILE, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def fetch_official_list(filename, local_path, default_list):
    """Descarga la lista oficial (marcas/escalas) desde la tienda principal con caché local."""
    try:
        url = f"{STORE_RAW_BASE}/{filename}?t={int(time.time())}"
        req = urllib.request.Request(url, headers={"User-Agent": "CeroComisionKitVendedor/1.2"})
        with urllib.request.urlopen(req, timeout=4) as resp:
            data = json.loads(resp.read().decode('utf-8'))
            if isinstance(data, list):
                with open(local_path, 'w', encoding='utf-8') as f:
                    json.dump(data, f, ensure_ascii=False, indent=2)
                return data
    except Exception:
        pass
    if os.path.exists(local_path):
        try:
            with open(local_path, 'r', encoding='utf-8') as f:
                return json.load(f)
        except Exception:
            pass
    return default_list


def read_marcas():
    default = ["Bandai", "Good Smile Company", "Hasegawa", "Italeri", "Revell", "Salvat", "Tamiya"]
    return sort_es(fetch_official_list('marcas.json', MARCAS_FILE, default))


def sort_escalas(items):
    def key_fn(s):
        txt = str(s or '').strip()
        m = re.match(r'^(\d+)\s*[/:\-]\s*(\d+)$', txt)
        if m:
            return (0, int(m.group(1)), int(m.group(2)), '')
        norm = unicodedata.normalize('NFKD', txt)
        clean = ''.join(c for c in norm if not unicodedata.combining(c)).lower()
        return (1, 0, 0, clean)
    return sorted(items, key=key_fn)


def read_escalas():
    default = ["1/12", "1/18", "1/24", "1/32", "1/35", "1/48", "1/64", "1/72", "1/100", "1/144", "Sin escala"]
    return sort_escalas(fetch_official_list('escalas.json', ESCALAS_FILE, default))


def read_taxonomia():
    """Descarga taxonomia.json oficial desde la tienda principal con caché local."""
    try:
        url = f"{STORE_RAW_BASE}/taxonomia.json?t={int(time.time())}"
        req = urllib.request.Request(url, headers={"User-Agent": "CeroComisionKitVendedor/1.5"})
        with urllib.request.urlopen(req, timeout=4) as resp:
            data = json.loads(resp.read().decode('utf-8'))
            if isinstance(data, dict) and data:
                with open(TAXONOMIA_FILE, 'w', encoding='utf-8') as f:
                    json.dump(data, f, ensure_ascii=False, indent=2)
                return data
    except Exception:
        pass
    if os.path.exists(TAXONOMIA_FILE):
        try:
            with open(TAXONOMIA_FILE, 'r', encoding='utf-8') as f:
                data = json.load(f)
                if isinstance(data, dict) and data:
                    return data
        except Exception:
            pass
    return {
        "Modelismo y Hobby": {
            "icono": "✈️",
            "subcategoria_label": "Temática / Subcategoría",
            "categorias": ["Diecast", "Figuras", "Impresión 3D", "Insumos y Herramientas", "Kits Plásticos", "Libros y Revistas"],
            "hints": {},
            "subcategorias": ["Aéreo", "Espacial", "Marítimo", "Sci-Fi / Mecha", "Terrestre", "Varios"],
            "marcas": ["AMT", "Bandai", "Good Smile Company", "Hasegawa", "Italeri", "Revell", "Salvat", "Tamiya", "Otra"],
            "condiciones": ["Usado - Como nuevo", "Usado - Buen estado", "Caja abierta / Bolsas cerradas", "Empezado", "Armado", "Con faltantes / Para repuesto", "Cerrado de época (NOS)"],
            "campos": [{"id": "escala", "label": "Escala", "tipo": "select", "filtrable": True, "opciones": ["1/12", "1/18", "1/24", "1/32", "1/35", "1/48", "1/64", "1/72", "1/100", "1/144", "1/350", "Sin escala"]}]
        },
        "Gaming Retro": {
            "icono": "🕹️",
            "subcategoria_label": "Plataforma / Consola",
            "categorias": ["Cartuchos y Juegos", "Consolas", "Joysticks y Accesorios", "Repuestos y Lotes", "Revistas y Guías"],
            "hints": {},
            "subcategorias": ["Atari / Arcade", "Family Game / Famicom / NES", "Game Boy / Portátiles", "Nintendo 64", "PC Retro", "PlayStation 1 / 2", "Sega Genesis / Mega Drive", "SNES / Super Famicom", "Otra"],
            "marcas": ["Atari", "Electrolab", "Genérico / Clon de época", "Nintendo", "NTDEC", "Sega", "Sony", "Otra"],
            "condiciones": ["Probado - Funciona perfecto", "Funciona con detalles", "Sin probar (como se encontró)", "Para repuesto / No enciende"],
            "campos": [
                {"id": "completitud", "label": "Completitud", "tipo": "select", "filtrable": True, "opciones": ["Suelto (Loose)", "Con caja", "Completo en caja (CIB)", "Con manual / folletos"]},
                {"id": "norma", "label": "Norma / Región", "tipo": "select", "filtrable": True, "opciones": ["PAL-N (Argentina)", "NTSC (USA)", "NTSC-J (Japón)", "Multinorma", "No aplica"]}
            ]
        }
    }


def infer_rubro_for_product(producto, taxonomia):
    rubros = list(taxonomia.keys())
    if not rubros:
        return ""
    r = (producto.get('rubro') or '').strip()
    if r and r in taxonomia:
        return r
    cat_low = (producto.get('categoria') or '').strip().lower()
    if cat_low:
        for rname, rdata in taxonomia.items():
            if any(c.lower() == cat_low for c in (rdata.get('categorias') or [])):
                return rname
    return rubros[0]


def extract_atributos_from_form(rubro, taxonomia, form):
    rdata = taxonomia.get(rubro) or {}
    atributos = {}
    for campo in (rdata.get('campos') or []):
        cid = campo.get('id')
        if not cid:
            continue
        val = (form.get(f'attr_{cid}') or '').strip()
        if val:
            atributos[cid] = val
    return atributos


def github_api_request(method, url, token, payload=None):
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "CeroComisionKitVendedor/1.0",
    }
    data = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(payload).encode('utf-8')
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.loads(resp.read().decode('utf-8'))


def github_get_file_meta(owner, repo, branch, remote_path, token):
    encoded_path = urllib.parse.quote(remote_path, safe='/')
    url = f"https://api.github.com/repos/{owner}/{repo}/contents/{encoded_path}?ref={urllib.parse.quote(branch)}"
    try:
        return github_api_request("GET", url, token)
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise


def github_put_file(owner, repo, branch, remote_path, raw_bytes, commit_msg, token, skip_if_same_size=False):
    existing = github_get_file_meta(owner, repo, branch, remote_path, token)
    if skip_if_same_size and existing and existing.get("size") == len(raw_bytes):
        return False  # Ya está subida exactamente igual

    encoded_path = urllib.parse.quote(remote_path, safe='/')
    url = f"https://api.github.com/repos/{owner}/{repo}/contents/{encoded_path}"
    payload = {
        "message": commit_msg,
        "content": base64.b64encode(raw_bytes).decode('ascii'),
        "branch": branch,
    }
    if existing and existing.get("sha"):
        payload["sha"] = existing["sha"]

    github_api_request("PUT", url, token, payload)
    return True


def worker_api_request(worker_url, path, vendor_id, vendor_key, payload=None, timeout=30):
    url = f"{worker_url.rstrip('/')}{path}"
    headers = {
        "X-Vendor-Id": vendor_id,
        "X-Vendor-Key": vendor_key,
        "User-Agent": "CeroComisionKitVendedor/1.1",
        "Content-Type": "application/json",
    }
    data = json.dumps(payload if payload is not None else {}).encode('utf-8')
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode('utf-8'))


def sync_from_github_if_needed(force=False):
    """Si el catálogo local está vacío (o force=True), baja productos.json y fotos desde el Portero."""
    cfg = read_config()
    worker_url = (cfg.get('worker_url') or '').strip()
    vendor_id = (cfg.get('vendedor_id') or '').strip()
    vendor_key = (cfg.get('vendor_key') or '').strip()

    local_prods = read_json()
    if local_prods and not force:
        return False

    # Modo seguro: Cloudflare Worker
    if worker_url and vendor_id and vendor_key:
        try:
            data = worker_api_request(worker_url, '/sync', vendor_id, vendor_key, {}, timeout=15)
            remote_limit = data.get('limite_productos')
            if remote_limit:
                try:
                    lim_int = max(1, min(200, int(remote_limit)))
                    if cfg.get('limite_productos') != lim_int:
                        cfg['limite_productos'] = lim_int
                        with open(CONFIG_FILE, 'w', encoding='utf-8') as cf:
                            json.dump(cfg, cf, ensure_ascii=False, indent=2)
                except Exception:
                    pass
            remote_prods = data.get('productos') or []
            img_base = (data.get('imageBaseUrl') or '').rstrip('/')
            if not isinstance(remote_prods, list) or len(remote_prods) == 0:
                return False

            if img_base:
                for p in remote_prods:
                    for img in (p.get('imagenes') or []):
                        if not img:
                            continue
                        local_img = os.path.join(IMAGE_DIR, img)
                        if not os.path.exists(local_img):
                            try:
                                img_url = f"{img_base}/{urllib.parse.quote(img)}"
                                req = urllib.request.Request(img_url, headers={"User-Agent": "CeroComisionKitVendedor/1.1"})
                                with urllib.request.urlopen(req, timeout=15) as r:
                                    with open(local_img, 'wb') as out:
                                        out.write(r.read())
                            except Exception:
                                pass

            write_json(remote_prods)
            write_publish_state(0, compute_catalog_hash(remote_prods))
            return True
        except Exception:
            return False

    # Fallback legado (solo para kits viejos con github_token)
    owner = (cfg.get('github_owner') or '').strip()
    repo = (cfg.get('github_repo') or '').strip()
    branch = (cfg.get('github_branch') or 'main').strip()
    carpeta = (cfg.get('carpeta') or '').strip().strip('/')
    token = (cfg.get('github_token') or '').strip()
    if not owner or not repo or not token:
        return False

    prefix = f"{carpeta}/" if carpeta else ""
    try:
        meta = github_get_file_meta(owner, repo, branch, f"{prefix}productos.json", token)
        if not meta or not meta.get('content'):
            return False
        raw_json = base64.b64decode(meta['content']).decode('utf-8')
        remote_prods = json.loads(raw_json)
        if not isinstance(remote_prods, list) or len(remote_prods) == 0:
            return False

        for p in remote_prods:
            for img in (p.get('imagenes') or []):
                if not img:
                    continue
                local_img = os.path.join(IMAGE_DIR, img)
                if not os.path.exists(local_img):
                    try:
                        img_meta = github_get_file_meta(owner, repo, branch, f"{prefix}imagenes/{img}", token)
                        if img_meta and img_meta.get('download_url'):
                            req = urllib.request.Request(img_meta['download_url'], headers={"User-Agent": "CeroComisionKitVendedor/1.0"})
                            with urllib.request.urlopen(req, timeout=15) as r:
                                with open(local_img, 'wb') as out:
                                    out.write(r.read())
                        elif img_meta and img_meta.get('content'):
                            with open(local_img, 'wb') as out:
                                out.write(base64.b64decode(img_meta['content']))
                    except Exception:
                        pass

        write_json(remote_prods)
        write_publish_state(0, compute_catalog_hash(remote_prods))
        return True
    except Exception:
        return False


@app.route('/')
def index():
    sync_from_github_if_needed(force=False)
    productos = read_json()
    if cleanup_and_sync_images(productos, IMAGE_DIR):
        write_json(productos)
    taxonomia = read_taxonomia()
    config = read_config()
    vendedor_nombre = config.get('nombre', 'Vendedor')
    ultimo_producto = productos[-1] if productos else None
    return render_template(
        'admin.html',
        productos=productos,
        taxonomia=taxonomia,
        rubros=list(taxonomia.keys()),
        vendedor_nombre=vendedor_nombre,
        max_productos=get_vendor_max_products(),
        ultimo_producto=ultimo_producto,
    )


@app.route('/favicon.ico')
def serve_favicon():
    return send_from_directory(BASE_DIR, 'icono.ico', mimetype='image/vnd.microsoft.icon')


@app.route('/imagenes/<filename>')
def serve_image(filename):
    return send_from_directory(IMAGE_DIR, filename)


@app.route('/api/imagenes/rotate', methods=['POST'])
def rotate_existing_image():
    fname = os.path.basename((request.json.get('filename') or '').strip())
    if not fname:
        return jsonify({"status": "error"}), 400
    full_path = os.path.join(IMAGE_DIR, fname)
    if not os.path.exists(full_path):
        return jsonify({"status": "error"}), 404
    try:
        with Image.open(full_path) as im:
            im = ImageOps.exif_transpose(im)
            rotated = im.rotate(-90, expand=True)
            ext = os.path.splitext(fname)[1].lower()
            if ext == '.webp':
                rotated.save(full_path, format='WEBP', quality=WEBP_QUALITY, method=6)
            elif ext in ('.jpg', '.jpeg'):
                rotated.convert('RGB').save(full_path, format='JPEG', quality=88)
            else:
                rotated.save(full_path)
        return jsonify({"status": "ok"})
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)}), 500


@app.route('/api/categorias', methods=['POST'])
def add_categoria():
    nueva = request.json.get('categoria', '').strip().title()
    if nueva:
        cats = read_categorias()
        if nueva not in cats:
            cats.append(nueva)
            write_categorias(cats)
    return jsonify({"status": "ok"})


def get_vendor_max_products():
    cfg = read_config()
    try:
        lim = int(cfg.get('limite_productos') or DEFAULT_MAX_PRODUCTS_PER_VENDOR)
        return max(1, min(200, lim))
    except Exception:
        return DEFAULT_MAX_PRODUCTS_PER_VENDOR


@app.route('/api/productos', methods=['POST'])
def add_producto():
    productos = read_json()
    max_prods = get_vendor_max_products()
    if len(productos) >= max_prods:
        return redirect(url_for('index', msg=f'Alcanzaste el límite de tu plan ({max_prods} productos).'))

    taxonomia = read_taxonomia()
    titulo = request.form.get('titulo', '').strip()
    rubro = request.form.get('rubro', '').strip()
    if rubro not in taxonomia and taxonomia:
        rubro = next(iter(taxonomia.keys()))
    categoria = request.form.get('categoria', '').strip()
    subcategoria = request.form.get('subcategoria', '').strip()
    precio = request.form.get('precio', '').strip()
    descripcion = request.form.get('descripcion', '').strip()
    estado = request.form.get('estado', 'Disponible').strip()
    condicion = request.form.get('condicion', '').strip()
    envio = request.form.get('envio', 'A coordinar').strip()
    marca = request.form.get('marca', '').strip()
    atributos = extract_atributos_from_form(rubro, taxonomia, request.form)
    escala = atributos.get('escala', '')
    detalles = request.form.get('detalles', '').strip()

    files = request.files.getlist('imagenes')[:MAX_IMAGES_PER_PRODUCT]
    try:
        rotations = json.loads(request.form.get('imagenes_rotaciones') or '[]')
    except Exception:
        rotations = []
    saved_images = []

    for idx, file in enumerate(files):
        if file and file.filename:
            rot = int(rotations[idx]) % 360 if idx < len(rotations) else 0
            saved_name = save_image_as_webp(file, IMAGE_DIR, rotate_cw=rot)
            if saved_name:
                saved_images.append(saved_name)

    now_ts = int(time.time())
    new_id = str(now_ts)

    nuevo_producto = {
        "id": new_id,
        "creado_en": now_ts,
        "titulo": titulo,
        "rubro": rubro,
        "categoria": categoria,
        "subcategoria": subcategoria,
        "precio": precio,
        "estado": estado,
        "condicion": condicion,
        "envio": envio,
        "marca": marca,
        "escala": escala,
        "atributos": atributos,
        "descripcion": descripcion,
        "detalles": detalles,
        "imagenes": saved_images,
    }

    productos.append(nuevo_producto)
    cleanup_and_sync_images(productos, IMAGE_DIR)
    write_json(productos)
    return redirect(url_for('index'))


@app.route('/api/productos/estado/<prod_id>', methods=['POST'])
def update_estado(prod_id):
    nuevo_estado = request.json.get('estado', 'Disponible').strip()
    productos = read_json()
    for p in productos:
        if str(p.get('id')) == str(prod_id):
            p['estado'] = nuevo_estado
            break
    write_json(productos)
    return jsonify({"status": "ok", "estado": nuevo_estado})


@app.route('/api/productos/delete/<prod_id>', methods=['POST'])
def delete_producto(prod_id):
    productos = read_json()
    productos = [p for p in productos if str(p.get('id')) != str(prod_id)]
    cleanup_and_sync_images(productos, IMAGE_DIR)
    write_json(productos)
    return redirect(url_for('index'))


@app.route('/edit/<prod_id>')
def edit_producto(prod_id):
    productos = read_json()
    producto = next((p for p in productos if str(p.get('id')) == str(prod_id)), None)
    if producto:
        taxonomia = read_taxonomia()
        rubro_actual = infer_rubro_for_product(producto, taxonomia)
        atributos = dict(producto.get('atributos') or {})
        if producto.get('escala') and 'escala' not in atributos:
            atributos['escala'] = producto.get('escala')
        return render_template(
            'edit.html',
            producto=producto,
            taxonomia=taxonomia,
            rubros=list(taxonomia.keys()),
            rubro_actual=rubro_actual,
            atributos_actuales=atributos,
        )
    return redirect(url_for('index'))


@app.route('/api/productos/edit/<prod_id>', methods=['POST'])
def update_producto(prod_id):
    productos = read_json()
    taxonomia = read_taxonomia()

    for p in productos:
        if str(p.get('id')) == str(prod_id):
            rubro = request.form.get('rubro', '').strip()
            if rubro not in taxonomia and taxonomia:
                rubro = next(iter(taxonomia.keys()))
            atributos = extract_atributos_from_form(rubro, taxonomia, request.form)
            p['titulo'] = request.form.get('titulo', '').strip()
            p['rubro'] = rubro
            p['categoria'] = request.form.get('categoria', '').strip()
            p['subcategoria'] = request.form.get('subcategoria', '').strip()
            p['precio'] = request.form.get('precio', '').strip()
            p['descripcion'] = request.form.get('descripcion', '').strip()
            p['estado'] = request.form.get('estado', 'Disponible').strip()
            p['condicion'] = request.form.get('condicion', '').strip()
            p['envio'] = request.form.get('envio', 'A coordinar').strip()
            p['marca'] = request.form.get('marca', '').strip()
            p['atributos'] = atributos
            p['escala'] = atributos.get('escala', '')
            p['detalles'] = request.form.get('detalles', '').strip()

            existing_imgs = p.get('imagenes', [])
            orden_raw = request.form.get('imagenes_orden')
            if orden_raw is not None:
                try:
                    parsed_orden = json.loads(orden_raw)
                    if isinstance(parsed_orden, list):
                        existing_set = set(existing_imgs)
                        existing_imgs = [x for x in parsed_orden if x in existing_set]
                except Exception:
                    pass

            files = request.files.getlist('imagenes')[:MAX_IMAGES_PER_PRODUCT]
            try:
                rotations = json.loads(request.form.get('imagenes_rotaciones') or '[]')
            except Exception:
                rotations = []
            saved_images = []

            for idx, file in enumerate(files):
                if file and file.filename:
                    rot = int(rotations[idx]) % 360 if idx < len(rotations) else 0
                    saved_name = save_image_as_webp(file, IMAGE_DIR, rotate_cw=rot)
                    if saved_name:
                        saved_images.append(saved_name)

            keep_existing = request.form.get('mantener_imagenes') == 'on'
            if saved_images:
                if keep_existing:
                    p['imagenes'] = (existing_imgs + saved_images)[:MAX_IMAGES_PER_PRODUCT]
                else:
                    p['imagenes'] = saved_images[:MAX_IMAGES_PER_PRODUCT]
            else:
                p['imagenes'] = existing_imgs[:MAX_IMAGES_PER_PRODUCT]
            break

    cleanup_and_sync_images(productos, IMAGE_DIR)
    write_json(productos)
    return redirect(url_for('index'))


@app.route('/api/publicar', methods=['POST'])
def publicar():
    if not PUBLISH_LOCK.acquire(blocking=False):
        return jsonify({
            "message": "⏳ Ya hay una publicación en curso. Esperá a que termine."
        }), 429

    try:
        cfg = read_config()
        worker_url = (cfg.get('worker_url') or '').strip()
        vendor_id = (cfg.get('vendedor_id') or '').strip()
        vendor_key = (cfg.get('vendor_key') or '').strip()

        owner = (cfg.get('github_owner') or '').strip()
        repo = (cfg.get('github_repo') or '').strip()
        branch = (cfg.get('github_branch') or 'main').strip()
        carpeta = (cfg.get('carpeta') or '').strip().strip('/')
        token = (cfg.get('github_token') or '').strip()
        nombre = cfg.get('nombre', 'Vendedor')

        use_worker = bool(worker_url and vendor_id and vendor_key)
        use_legacy_gh = bool(owner and repo and token)

        if not use_worker and not use_legacy_gh:
            return jsonify({
                "message": "Falta configurar config_vendedor.json. Pedile al administrador un Kit actualizado."
            }), 400

        productos = read_json()
        current_hash = compute_catalog_hash(productos)
        pub_state = read_publish_state()

        # 1. Evitar publicaciones vacías si no cambió nada
        if pub_state.get('last_hash') == current_hash:
            return jsonify({
                "message": "✅ Ya está todo publicado. No hay cambios nuevos para subir.",
                "unchanged": True
            })

        # 2. Cooldown anti-spam entre publicaciones
        now = time.time()
        elapsed = now - float(pub_state.get('last_ts') or 0)
        if elapsed < PUBLISH_COOLDOWN_SECONDS:
            wait_sec = int(PUBLISH_COOLDOWN_SECONDS - elapsed) + 1
            return jsonify({
                "message": f"⏳ Esperá {wait_sec} segundos antes de volver a publicar.",
                "retry_after": wait_sec
            }), 429

        referenced_imgs = []
        for p in productos:
            for img in (p.get('imagenes') or []):
                if img and img not in referenced_imgs:
                    referenced_imgs.append(img)

        if use_worker:
            # --- MODO SEGURO: PUBLICAR A TRAVÉS DEL PORTERO DE CLOUDFLARE ---
            imagenes_payload = []
            for img in referenced_imgs:
                local_path = os.path.join(IMAGE_DIR, img)
                if os.path.exists(local_path):
                    with open(local_path, 'rb') as fh:
                        raw = fh.read()
                    imagenes_payload.append({
                        "filename": img,
                        "content_base64": base64.b64encode(raw).decode('ascii'),
                    })

            result = worker_api_request(
                worker_url,
                '/publish',
                vendor_id,
                vendor_key,
                {"productos": productos, "imagenes": imagenes_payload},
                timeout=45,
            )
            uploaded_imgs = int(result.get('uploaded_imgs', 0))
        else:
            # --- MODO LEGADO DIRECTO ---
            prefix = f"{carpeta}/" if carpeta else ""
            uploaded_imgs = 0
            for img in referenced_imgs:
                local_path = os.path.join(IMAGE_DIR, img)
                if os.path.exists(local_path):
                    with open(local_path, 'rb') as fh:
                        raw = fh.read()
                    remote_img_path = f"{prefix}imagenes/{img}"
                    was_uploaded = github_put_file(
                        owner, repo, branch, remote_img_path, raw,
                        f"Imagen {img} ({nombre})", token, skip_if_same_size=True
                    )
                    if was_uploaded:
                        uploaded_imgs += 1

            json_bytes = json.dumps(productos, ensure_ascii=False, indent=2).encode('utf-8')
            github_put_file(
                owner, repo, branch, f"{prefix}productos.json", json_bytes,
                f"Actualizar catalogo de {nombre}", token, skip_if_same_size=False
            )

        write_publish_state(time.time(), current_hash)

        extra = f" ({uploaded_imgs} foto(s) nueva(s))" if uploaded_imgs else ""
        return jsonify({
            "message": f"🚀 ¡Publicado con éxito{extra}! En 1 a 2 minutos tus productos aparecen en la tienda.",
            "cooldown": PUBLISH_COOLDOWN_SECONDS
        })
    except urllib.error.HTTPError as e:
        err_msg = None
        try:
            err_body = json.loads(e.read().decode('utf-8'))
            err_msg = err_body.get('message')
        except Exception:
            pass
        if err_msg:
            return jsonify({"message": err_msg}), e.code
        if e.code in (401, 403):
            return jsonify({"message": "Tu acceso fue pausado o revocado. Consultá con el administrador."}), 403
        return jsonify({"message": f"Error al publicar (HTTP {e.code})."}), 500
    except Exception as e:
        return jsonify({"message": f"Error de conexión al publicar: {e}"}), 500
    finally:
        PUBLISH_LOCK.release()


if __name__ == '__main__':
    app.run(debug=True, port=5006)
