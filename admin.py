import os
import io
import re
import hmac
import hashlib
import secrets
import unicodedata
import json
import zipfile
import subprocess
import time
import urllib.request
from flask import Flask, render_template, request, jsonify, redirect, url_for, send_file
from werkzeug.utils import secure_filename
from PIL import Image, ImageOps

MAX_IMAGES_PER_PRODUCT = 6
MAX_IMG_DIMENSION = 1200
MAX_IMG_INPUT_BYTES = 15 * 1024 * 1024  # 15 MB entrada antes de comprimir
WEBP_QUALITY = 82
IMAGE_EXTENSIONS = {'.webp', '.jpg', '.jpeg', '.png', '.gif', '.bmp'}
PROTECTED_IMAGE_FILES = {'.gitkeep', 'qr-tienda.png'}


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

app = Flask(__name__)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
JSON_FILE = os.path.join(BASE_DIR, 'productos.json')
TAXONOMIA_FILE = os.path.join(BASE_DIR, 'taxonomia.json')
CATS_FILE = os.path.join(BASE_DIR, 'categorias.json')
SUBCATS_FILE = os.path.join(BASE_DIR, 'subcategorias.json')
MARCAS_FILE = os.path.join(BASE_DIR, 'marcas.json')
ESCALAS_FILE = os.path.join(BASE_DIR, 'escalas.json')
VENDORS_FILE = os.path.join(BASE_DIR, 'vendedores.json')
VENDORS_PRIVATE_FILE = os.path.join(BASE_DIR, 'vendedores_privado_local.json')
LOCAL_GH_FILE = os.path.join(BASE_DIR, 'github_vendedores_local.json')
KIT_DIR = os.path.join(BASE_DIR, 'kit_vendedor')
IMAGE_DIR = os.path.join(BASE_DIR, 'imagenes')

def read_json():
    if not os.path.exists(JSON_FILE):
        return []
    with open(JSON_FILE, 'r', encoding='utf-8') as f:
        return json.load(f)

def write_json(data):
    with open(JSON_FILE, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=2)

def sort_es(items):
    """Ordena alfabéticamente A-Z en español ignorando mayúsculas y tildes."""
    def key_fn(s):
        norm = unicodedata.normalize('NFKD', str(s or '').strip())
        return ''.join(c for c in norm if not unicodedata.combining(c)).lower()
    return sorted(items, key=key_fn)

def read_categorias():
    if not os.path.exists(CATS_FILE):
        return sort_es(["Kits Plásticos", "Libros", "Figuras", "Diecast"])
    with open(CATS_FILE, 'r', encoding='utf-8') as f:
        return sort_es(json.load(f))

def write_categorias(data):
    with open(CATS_FILE, 'w', encoding='utf-8') as f:
        json.dump(sort_es(data), f, ensure_ascii=False, indent=2)

def read_subcategorias():
    if not os.path.exists(SUBCATS_FILE):
        return sort_es(["Aéreo", "Espacial", "Marítimo", "Terrestre"])
    with open(SUBCATS_FILE, 'r', encoding='utf-8') as f:
        return sort_es(json.load(f))

def write_subcategorias(data):
    with open(SUBCATS_FILE, 'w', encoding='utf-8') as f:
        json.dump(sort_es(data), f, ensure_ascii=False, indent=2)

def read_marcas():
    if not os.path.exists(MARCAS_FILE):
        return sort_es(["Bandai", "Good Smile Company", "Hasegawa", "Italeri", "Revell", "Salvat", "Tamiya"])
    with open(MARCAS_FILE, 'r', encoding='utf-8') as f:
        return sort_es(json.load(f))

def write_marcas(data):
    with open(MARCAS_FILE, 'w', encoding='utf-8') as f:
        json.dump(sort_es(data), f, ensure_ascii=False, indent=2)

def sort_escalas(items):
    """Ordena escalas numéricas (1/12, 1/35, 1/350...) de menor a mayor y texto abajo A-Z."""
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
    if not os.path.exists(ESCALAS_FILE):
        return sort_escalas(["1/12", "1/18", "1/24", "1/32", "1/35", "1/48", "1/64", "1/72", "1/100", "1/144", "Sin escala"])
    with open(ESCALAS_FILE, 'r', encoding='utf-8') as f:
        return sort_escalas(json.load(f))

def write_escalas(data):
    with open(ESCALAS_FILE, 'w', encoding='utf-8') as f:
        json.dump(sort_escalas(data), f, ensure_ascii=False, indent=2)

def read_taxonomia():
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
            "categorias": read_categorias(),
            "hints": {},
            "subcategorias": read_subcategorias(),
            "marcas": read_marcas(),
            "condiciones": ["Usado - Como nuevo", "Usado - Buen estado", "Con faltantes"],
            "campos": [{"id": "escala", "label": "Escala", "tipo": "select", "filtrable": True, "opciones": read_escalas()}]
        }
    }

def write_taxonomia(data):
    with open(TAXONOMIA_FILE, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=2)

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

def read_vendedores():
    if not os.path.exists(VENDORS_FILE):
        default_vendors = [
            {
                "id": "ricky",
                "nombre": "Ricky",
                "whatsapp": "5491165827370",
                "baseUrl": "./",
                "activo": True,
                "esPrincipal": True,
                "destacados": []
            }
        ]
        write_vendedores(default_vendors)
        return default_vendors
    with open(VENDORS_FILE, 'r', encoding='utf-8') as f:
        return json.load(f)

def write_vendedores(data):
    with open(VENDORS_FILE, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=2)

def read_vendedores_privados():
    if not os.path.exists(VENDORS_PRIVATE_FILE):
        return {}
    try:
        with open(VENDORS_PRIVATE_FILE, 'r', encoding='utf-8') as f:
            data = json.load(f)
            return data if isinstance(data, dict) else {}
    except Exception:
        return {}

def write_vendedores_privados(data):
    with open(VENDORS_PRIVATE_FILE, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=2)

def read_local_gh_config():
    default_cfg = {
        "github_owner": "rick-0019",
        "github_repo": "vendedores-tienda",
        "github_branch": "main",
        "worker_url": "",
        "master_secret": "",
        "github_token": ""
    }
    if not os.path.exists(LOCAL_GH_FILE):
        return default_cfg
    try:
        with open(LOCAL_GH_FILE, 'r', encoding='utf-8') as f:
            data = json.load(f)
            default_cfg.update(data)
    except Exception:
        pass
    return default_cfg

def compute_vendor_key(master_secret, vendor_id, key_version=1):
    msg = f"{vendor_id}:{key_version}".encode('utf-8')
    digest = hmac.new(master_secret.encode('utf-8'), msg, hashlib.sha256).hexdigest()
    return f"vdr_{key_version}_{digest[:32]}"

def write_local_gh_config(data):
    with open(LOCAL_GH_FILE, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=2)

def slugify_vendor(name):
    slug = re.sub(r'[^a-z0-9]+', '-', name.strip().lower()).strip('-')
    return slug or f"vendedor-{int(time.time())}"

def normalize_base_url(url):
    u = (url or '').strip()
    if not u or u == './':
        return './'
    if not u.endswith('/'):
        u += '/'
    return u

@app.route('/')
def index():
    productos = read_json()
    if cleanup_and_sync_images(productos, IMAGE_DIR):
        write_json(productos)
    taxonomia = read_taxonomia()
    categorias = read_categorias()
    subcategorias = read_subcategorias()
    marcas = read_marcas()
    escalas = read_escalas()
    vendedores = read_vendedores()
    vendedores_privados = read_vendedores_privados()
    gh_config = read_local_gh_config()
    principal = next((v for v in vendedores if v.get('esPrincipal')), vendedores[0] if vendedores else None)
    principal_id = principal['id'] if principal else 'ricky'
    principal_destacados = set(str(x) for x in (principal.get('destacados', []) if principal else []))
    ultimo_producto = productos[-1] if productos else None
    return render_template(
        'admin.html',
        productos=productos,
        taxonomia=taxonomia,
        rubros=list(taxonomia.keys()),
        categorias=categorias,
        subcategorias=subcategorias,
        marcas=marcas,
        escalas=escalas,
        vendedores=vendedores,
        vendedores_privados=vendedores_privados,
        gh_config=gh_config,
        principal_id=principal_id,
        principal_destacados=principal_destacados,
        ultimo_producto=ultimo_producto
    )

@app.route('/favicon.ico')
def serve_favicon():
    from flask import send_from_directory
    return send_from_directory(BASE_DIR, 'favicon.ico', mimetype='image/vnd.microsoft.icon')

@app.route('/imagenes/<filename>')
def serve_image(filename):
    from flask import send_from_directory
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

@app.route('/tienda')
def preview_store():
    from flask import send_from_directory
    return send_from_directory(BASE_DIR, 'index.html')

@app.route('/productos.json')
def serve_productos_json():
    from flask import send_from_directory
    return send_from_directory(BASE_DIR, 'productos.json')

@app.route('/taxonomia.json')
def serve_taxonomia_json():
    from flask import send_from_directory
    return send_from_directory(BASE_DIR, 'taxonomia.json')

@app.route('/api/taxonomia/add', methods=['POST'])
def taxonomia_add():
    data = request.get_json(silent=True) or {}
    rubro = (data.get('rubro') or '').strip()
    campo = (data.get('campo') or '').strip()
    valor = (data.get('valor') or '').strip()
    categoria = (data.get('categoria') or '').strip()
    if not rubro or not campo or not valor:
        return jsonify({"status": "error", "message": "Faltan datos."}), 400
    tax = read_taxonomia()
    if rubro not in tax:
        return jsonify({"status": "error", "message": "Rubro no encontrado."}), 404
    rdata = tax[rubro]
    if campo == 'subcategorias' and categoria and isinstance(rdata.get('subcategorias_por_categoria'), dict):
        spc = rdata['subcategorias_por_categoria']
        lst = spc.get(categoria) or []
        if valor.lower() not in {x.lower() for x in lst}:
            lst.append(valor)
            spc[categoria] = sort_es(lst)
            write_taxonomia(tax)
    elif campo in ('categorias', 'subcategorias', 'marcas', 'condiciones'):
        lst = rdata.get(campo) or []
        if valor.lower() not in {x.lower() for x in lst}:
            lst.append(valor)
            rdata[campo] = sort_es(lst) if campo != 'condiciones' else lst
            write_taxonomia(tax)
    elif campo.startswith('campo:'):
        cid = campo.split(':', 1)[1]
        for c in (rdata.get('campos') or []):
            if c.get('id') == cid and c.get('tipo') == 'select':
                opts = c.get('opciones') or []
                if valor.lower() not in {x.lower() for x in opts}:
                    opts.append(valor)
                    c['opciones'] = sort_escalas(opts) if cid == 'escala' else sort_es(opts)
                    write_taxonomia(tax)
                break
    else:
        return jsonify({"status": "error", "message": "Campo no soportado."}), 400
    return jsonify({"status": "ok", "taxonomia": tax})

@app.route('/api/taxonomia/delete', methods=['POST'])
def taxonomia_delete():
    data = request.get_json(silent=True) or {}
    rubro = (data.get('rubro') or '').strip()
    campo = (data.get('campo') or '').strip()
    valor = (data.get('valor') or '').strip()
    categoria = (data.get('categoria') or '').strip()
    if not rubro or not campo or not valor:
        return jsonify({"status": "error", "message": "Faltan datos."}), 400
    tax = read_taxonomia()
    if rubro not in tax:
        return jsonify({"status": "error", "message": "Rubro no encontrado."}), 404
    rdata = tax[rubro]
    if campo == 'subcategorias' and categoria and isinstance(rdata.get('subcategorias_por_categoria'), dict):
        spc = rdata['subcategorias_por_categoria']
        if categoria in spc:
            spc[categoria] = [x for x in (spc.get(categoria) or []) if x.lower() != valor.lower()]
            write_taxonomia(tax)
    elif campo in ('categorias', 'subcategorias', 'marcas', 'condiciones'):
        lst = rdata.get(campo) or []
        rdata[campo] = [x for x in lst if x.lower() != valor.lower()]
        write_taxonomia(tax)
    elif campo.startswith('campo:'):
        cid = campo.split(':', 1)[1]
        for c in (rdata.get('campos') or []):
            if c.get('id') == cid and c.get('tipo') == 'select':
                c['opciones'] = [x for x in (c.get('opciones') or []) if x.lower() != valor.lower()]
                write_taxonomia(tax)
                break
    else:
        return jsonify({"status": "error", "message": "Campo no soportado."}), 400
    return jsonify({"status": "ok", "taxonomia": tax})

@app.route('/categorias.json')
def serve_categorias_json():
    from flask import send_from_directory
    return send_from_directory(BASE_DIR, 'categorias.json')

@app.route('/vendedores.json')
def serve_vendedores_json():
    from flask import send_from_directory
    return send_from_directory(BASE_DIR, 'vendedores.json')

@app.route('/marcas.json')
def serve_marcas_json():
    from flask import send_from_directory
    return send_from_directory(BASE_DIR, 'marcas.json')

@app.route('/escalas.json')
def serve_escalas_json():
    from flask import send_from_directory
    return send_from_directory(BASE_DIR, 'escalas.json')

@app.route('/api/marcas', methods=['POST'])
def add_marca():
    nueva = (request.json.get('marca') or '').strip()
    if nueva:
        marcas = read_marcas()
        if nueva.lower() not in {m.lower() for m in marcas}:
            marcas.append(nueva)
            write_marcas(marcas)
    return jsonify({"status": "ok"})

@app.route('/api/marcas/delete', methods=['POST'])
def delete_marca():
    objetivo = (request.json.get('marca') or '').strip()
    if objetivo:
        marcas = [m for m in read_marcas() if m.lower() != objetivo.lower()]
        write_marcas(marcas)
    return jsonify({"status": "ok"})

@app.route('/api/escalas', methods=['POST'])
def add_escala():
    nueva = (request.json.get('escala') or '').strip()
    if nueva:
        escalas = read_escalas()
        if nueva.lower() not in {e.lower() for e in escalas}:
            escalas.append(nueva)
            write_escalas(escalas)
    return jsonify({"status": "ok"})

@app.route('/api/escalas/delete', methods=['POST'])
def delete_escala():
    objetivo = (request.json.get('escala') or '').strip()
    if objetivo:
        escalas = [e for e in read_escalas() if e.lower() != objetivo.lower()]
        write_escalas(escalas)
    return jsonify({"status": "ok"})

@app.route('/api/categorias', methods=['POST'])
def add_categoria():
    nueva = request.json.get('categoria', '').strip().title()
    if nueva:
        cats = read_categorias()
        if nueva.lower() not in {c.lower() for c in cats}:
            cats.append(nueva)
            write_categorias(cats)
    return jsonify({"status": "ok"})

@app.route('/api/categorias/delete', methods=['POST'])
def delete_categoria():
    objetivo = (request.json.get('categoria') or '').strip()
    if objetivo:
        cats = [c for c in read_categorias() if c.lower() != objetivo.lower()]
        write_categorias(cats)
    return jsonify({"status": "ok"})

@app.route('/subcategorias.json')
def serve_subcategorias_json():
    from flask import send_from_directory
    return send_from_directory(BASE_DIR, 'subcategorias.json')

@app.route('/api/subcategorias', methods=['POST'])
def add_subcategoria():
    nueva = (request.json.get('subcategoria') or '').strip()
    if nueva:
        subs = read_subcategorias()
        if nueva.lower() not in {s.lower() for s in subs}:
            subs.append(nueva)
            write_subcategorias(subs)
    return jsonify({"status": "ok"})

@app.route('/api/subcategorias/delete', methods=['POST'])
def delete_subcategoria():
    objetivo = (request.json.get('subcategoria') or '').strip()
    if objetivo:
        subs = [s for s in read_subcategorias() if s.lower() != objetivo.lower()]
        write_subcategorias(subs)
    return jsonify({"status": "ok"})

@app.route('/api/productos', methods=['POST'])
def add_producto():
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
            
    productos = read_json()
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
        "imagenes": saved_images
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
            atributos_actuales=atributos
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
            
            # Orden y conservación de imágenes existentes elegidas en edit.html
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

# --- GESTIÓN DE VENDEDORES Y DESTACADOS (SOLO DUEÑO DE LA TIENDA) ---

@app.route('/api/vendedores/github-config', methods=['POST'])
def save_github_config():
    data = request.get_json(silent=True) or {}
    cfg = read_local_gh_config()
    cfg['github_owner'] = (data.get('github_owner') or cfg['github_owner']).strip()
    cfg['github_repo'] = (data.get('github_repo') or cfg['github_repo']).strip()
    cfg['github_branch'] = (data.get('github_branch') or 'main').strip()
    cfg['worker_url'] = (data.get('worker_url') or '').strip().rstrip('/')

    new_secret = (data.get('master_secret') or '').strip()
    if new_secret:
        cfg['master_secret'] = new_secret
    # Limpiamos token viejo de GitHub si ya configuraron el Worker
    if cfg['worker_url'] and cfg['master_secret']:
        cfg['github_token'] = ''

    write_local_gh_config(cfg)
    return jsonify({"status": "ok", "ready": bool(cfg.get('worker_url') and cfg.get('master_secret'))})

@app.route('/api/vendedores/generate-secret', methods=['POST'])
def generate_master_secret():
    return jsonify({"secret": secrets.token_hex(24)})

@app.route('/api/vendedores/<vid>/rotate-key', methods=['POST'])
def rotate_vendor_key(vid):
    vendedores = read_vendedores()
    for v in vendedores:
        if v.get('id') == vid and not v.get('esPrincipal'):
            v['key_version'] = int(v.get('key_version', 1)) + 1
            write_vendedores(vendedores)
            return jsonify({"status": "ok", "key_version": v['key_version']})
    return jsonify({"status": "error", "message": "Vendedor no encontrado."}), 404

@app.route('/api/vendedores', methods=['POST'])
def add_vendedor():
    data = request.get_json(silent=True) or request.form
    nombre = (data.get('nombre') or '').strip()  # Nickname público
    whatsapp = re.sub(r'[^\d]', '', (data.get('whatsapp') or '').strip())
    custom_url = (data.get('baseUrl') or '').strip()
    plan = (data.get('plan') or 'Plan Gratis').strip()
    rol = (data.get('rol') or '').strip()
    try:
        limite_destacados = max(0, int(data.get('limite_destacados', 0)))
    except Exception:
        limite_destacados = 0
    try:
        limite_productos = max(1, min(200, int(data.get('limite_productos', 15))))
    except Exception:
        limite_productos = 15

    # Datos estrictamente privados (NUNCA van a vendedores.json ni a GitHub)
    nombre_real = (data.get('nombre_real') or '').strip()
    email = (data.get('email') or '').strip()
    sistema_operativo = (data.get('sistema_operativo') or '').strip()
    notas = (data.get('notas') or '').strip()

    if not nombre or not whatsapp:
        return jsonify({"status": "error", "message": "Completá nickname y WhatsApp del vendedor."}), 400

    vendedores = read_vendedores()
    vid = slugify_vendor(nombre)
    existing_ids = {v['id'] for v in vendedores}
    base_vid = vid
    counter = 2
    while vid in existing_ids:
        vid = f"{base_vid}-{counter}"
        counter += 1

    if custom_url:
        base_url = normalize_base_url(custom_url)
    else:
        gh = read_local_gh_config()
        owner = gh.get('github_owner', '').strip()
        repo = gh.get('github_repo', '').strip()
        if not owner or not repo:
            return jsonify({"status": "error", "message": "Configurá primero tu usuario y repo de vendedores arriba."}), 400
        base_url = f"https://{owner}.github.io/{repo}/{vid}/"

    nuevo = {
        "id": vid,
        "nombre": nombre,
        "whatsapp": whatsapp,
        "baseUrl": base_url,
        "activo": True,
        "esPrincipal": False,
        "key_version": 1,
        "plan": plan,
        "rol": rol,
        "limite_productos": limite_productos,
        "limite_destacados": limite_destacados,
        "destacados": [],
        "ocultos": []
    }
    vendedores.append(nuevo)
    write_vendedores(vendedores)

    privados = read_vendedores_privados()
    privados[vid] = {
        "nombre_real": nombre_real,
        "email": email,
        "sistema_operativo": sistema_operativo,
        "notas": notas
    }
    write_vendedores_privados(privados)
    return jsonify({"status": "ok", "vendedor": nuevo})

@app.route('/api/vendedores/<vid>/update', methods=['POST'])
def update_vendedor(vid):
    data = request.get_json(silent=True) or {}
    vendedores = read_vendedores()
    target = next((v for v in vendedores if v.get('id') == vid), None)
    if not target:
        return jsonify({"status": "error", "message": "Vendedor no encontrado."}), 404

    nombre = (data.get('nombre') or target.get('nombre', '')).strip()
    whatsapp = re.sub(r'[^\d]', '', (data.get('whatsapp') or target.get('whatsapp', '')).strip())
    if nombre:
        target['nombre'] = nombre
    if whatsapp:
        target['whatsapp'] = whatsapp
    if 'plan' in data:
        target['plan'] = (data.get('plan') or '').strip()
    if 'rol' in data:
        target['rol'] = (data.get('rol') or '').strip()
    if 'limite_destacados' in data:
        try:
            target['limite_destacados'] = max(0, int(data.get('limite_destacados', 0)))
        except Exception:
            pass
    if 'limite_productos' in data:
        try:
            target['limite_productos'] = max(1, min(200, int(data.get('limite_productos', 15))))
        except Exception:
            pass
    write_vendedores(vendedores)

    privados = read_vendedores_privados()
    privados[vid] = {
        "nombre_real": (data.get('nombre_real') or '').strip(),
        "email": (data.get('email') or '').strip(),
        "sistema_operativo": (data.get('sistema_operativo') or '').strip(),
        "notas": (data.get('notas') or '').strip()
    }
    write_vendedores_privados(privados)
    return jsonify({"status": "ok"})

@app.route('/api/vendedores/<vid>/kit.zip', methods=['GET'])
def download_vendor_kit(vid):
    vendedores = read_vendedores()
    vendor = next((v for v in vendedores if v.get('id') == vid), None)
    if not vendor or vendor.get('esPrincipal'):
        return jsonify({"status": "error", "message": "Vendedor no encontrado."}), 404

    gh = read_local_gh_config()
    worker_url = (gh.get('worker_url') or '').strip().rstrip('/')
    master_secret = (gh.get('master_secret') or '').strip()

    if not worker_url or not master_secret:
        return jsonify({
            "status": "error",
            "message": "Primero guardá la URL del Worker de Cloudflare y tu Clave Maestra en 'Configuración del Portero Seguro'."
        }), 400

    if not os.path.isdir(KIT_DIR):
        return jsonify({"status": "error", "message": "No se encontró la carpeta kit_vendedor."}), 500

    key_version = int(vendor.get('key_version', 1))
    vendor_key = compute_vendor_key(master_secret, vendor['id'], key_version)

    # SIN ningún token de GitHub: solo su clave única personal que únicamente abre su carpeta
    vendor_cfg = {
        "vendedor_id": vendor['id'],
        "nombre": vendor['nombre'],
        "worker_url": worker_url,
        "vendor_key": vendor_key,
        "limite_productos": int(vendor.get('limite_productos', 15) or 15),
    }

    mem_zip = io.BytesIO()
    folder_prefix = f"kit_{vendor['id']}"
    with zipfile.ZipFile(mem_zip, 'w', zipfile.ZIP_DEFLATED) as zf:
        for root, _, files in os.walk(KIT_DIR):
            if '__pycache__' in root:
                continue
            for fname in files:
                if fname in ('config_vendedor.json', 'taxonomia.json', '.synced_images.json', '.last_publish.json') or fname.endswith('.pyc'):
                    continue
                full_path = os.path.join(root, fname)
                rel_path = os.path.relpath(full_path, KIT_DIR)
                zf.write(full_path, os.path.join(folder_prefix, rel_path))
        zf.writestr(
            os.path.join(folder_prefix, 'taxonomia.json'),
            json.dumps(read_taxonomia(), ensure_ascii=False, indent=2)
        )
        zf.writestr(
            os.path.join(folder_prefix, 'config_vendedor.json'),
            json.dumps(vendor_cfg, ensure_ascii=False, indent=2)
        )

    mem_zip.seek(0)
    return send_file(
        mem_zip,
        mimetype='application/zip',
        as_attachment=True,
        download_name=f"kit_{vendor['id']}.zip"
    )

@app.route('/api/vendedores/<vid>/toggle', methods=['POST'])
def toggle_vendedor(vid):
    vendedores = read_vendedores()
    for v in vendedores:
        if v.get('id') == vid:
            if v.get('esPrincipal'):
                return jsonify({"status": "error", "message": "No podés desactivar la tienda principal."}), 400
            v['activo'] = not bool(v.get('activo', True))
            write_vendedores(vendedores)
            return jsonify({"status": "ok", "activo": v['activo']})
    return jsonify({"status": "error", "message": "Vendedor no encontrado."}), 404

@app.route('/api/vendedores/<vid>/delete', methods=['POST'])
def delete_vendedor(vid):
    vendedores = read_vendedores()
    target = next((v for v in vendedores if v.get('id') == vid), None)
    if not target:
        return jsonify({"status": "error", "message": "Vendedor no encontrado."}), 404
    if target.get('esPrincipal'):
        return jsonify({"status": "error", "message": "No podés eliminar la tienda principal."}), 400
    vendedores = [v for v in vendedores if v.get('id') != vid]
    write_vendedores(vendedores)
    privados = read_vendedores_privados()
    if vid in privados:
        del privados[vid]
        write_vendedores_privados(privados)
    return jsonify({"status": "ok"})

@app.route('/api/vendedores/<vid>/destacado', methods=['POST'])
def toggle_destacado(vid):
    data = request.get_json(silent=True) or {}
    prod_id = str(data.get('prod_id', '')).strip()
    if not prod_id:
        return jsonify({"status": "error", "message": "Falta el ID del producto."}), 400

    vendedores = read_vendedores()
    for v in vendedores:
        if v.get('id') == vid:
            destacados = [str(x) for x in v.get('destacados', [])]
            if prod_id in destacados:
                destacados.remove(prod_id)
                is_featured = False
            else:
                destacados.append(prod_id)
                is_featured = True
            v['destacados'] = destacados
            write_vendedores(vendedores)
            return jsonify({"status": "ok", "destacado": is_featured})
    return jsonify({"status": "error", "message": "Vendedor no encontrado."}), 404

@app.route('/api/vendedores/<vid>/ocultar', methods=['POST'])
def toggle_oculto_vendedor(vid):
    data = request.get_json(silent=True) or {}
    prod_id = str(data.get('prod_id', '')).strip()
    if not prod_id:
        return jsonify({"status": "error", "message": "Falta el ID del producto."}), 400

    vendedores = read_vendedores()
    for v in vendedores:
        if v.get('id') == vid:
            ocultos = [str(x) for x in v.get('ocultos', [])]
            if prod_id in ocultos:
                ocultos.remove(prod_id)
                is_hidden = False
            else:
                ocultos.append(prod_id)
                is_hidden = True
            v['ocultos'] = ocultos
            write_vendedores(vendedores)
            return jsonify({"status": "ok", "oculto": is_hidden})
    return jsonify({"status": "error", "message": "Vendedor no encontrado."}), 404

@app.route('/api/vendedores/<vid>/productos', methods=['GET'])
def get_vendedor_productos(vid):
    vendedores = read_vendedores()
    vendor = next((v for v in vendedores if v.get('id') == vid), None)
    if not vendor:
        return jsonify({"status": "error", "message": "Vendedor no encontrado."}), 404

    destacados = set(str(x) for x in vendor.get('destacados', []))
    ocultos = set(str(x) for x in vendor.get('ocultos', []))
    base_url = normalize_base_url(vendor.get('baseUrl', './'))

    try:
        if base_url == './':
            prods = read_json()
        else:
            url = f"{base_url}productos.json?t={int(time.time())}"
            req = urllib.request.Request(url, headers={'User-Agent': 'CeroComisionAdmin/1.0'})
            with urllib.request.urlopen(req, timeout=8) as resp:
                prods = json.loads(resp.read().decode('utf-8'))
        result = []
        is_principal = bool(vendor.get('esPrincipal'))
        for p in reversed(prods or []):
            pid = str(p.get('id', ''))
            imgs = p.get('imagenes') or []
            img_urls = []
            for im_name in imgs:
                if not im_name:
                    continue
                if im_name.startswith(('http://', 'https://')):
                    img_urls.append(im_name)
                elif base_url == './':
                    img_urls.append(f"/imagenes/{im_name}")
                else:
                    img_urls.append(f"{base_url}imagenes/{im_name}")
            thumb_url = img_urls[0] if img_urls else ''
            global_id = pid if is_principal else f"{vid}-{pid}"
            result.append({
                "id": pid,
                "global_id": global_id,
                "vendedor_nombre": vendor.get('nombre', vid),
                "titulo": p.get('titulo', 'Sin título'),
                "rubro": p.get('rubro', ''),
                "categoria": p.get('categoria', ''),
                "subcategoria": p.get('subcategoria', ''),
                "marca": p.get('marca', ''),
                "escala": p.get('escala', ''),
                "atributos": p.get('atributos') or {},
                "condicion": p.get('condicion', ''),
                "descripcion": p.get('descripcion', ''),
                "detalles": p.get('detalles', ''),
                "precio": p.get('precio', ''),
                "estado": p.get('estado', 'Disponible'),
                "thumb_url": thumb_url,
                "imagenes_urls": img_urls,
                "destacado": pid in destacados,
                "oculto": pid in ocultos
            })
        return jsonify({"status": "ok", "productos": result})
    except Exception as e:
        return jsonify({"status": "error", "message": f"No se pudo leer el catálogo de {vendor.get('nombre')}: {e}"}), 502

@app.route('/api/stats', methods=['GET'])
def get_store_stats():
    gh = read_local_gh_config()
    worker_url = (gh.get('worker_url') or '').strip().rstrip('/')
    master_secret = (gh.get('master_secret') or '').strip()
    if not worker_url or not master_secret:
        return jsonify({"status": "error", "message": "Configurá primero el Worker y la Clave Maestra en la pestaña Vendedores."}), 400
    try:
        req = urllib.request.Request(
            f"{worker_url}/stats",
            headers={
                "X-Admin-Secret": master_secret,
                "User-Agent": "CeroComisionAdmin/1.0"
            },
            method="GET"
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read().decode('utf-8'))
        return jsonify({"status": "ok", **data})
    except Exception as e:
        return jsonify({"status": "error", "message": f"No se pudieron consultar las estadísticas: {e}"}), 502

@app.route('/api/stats/reset', methods=['POST'])
def reset_store_stats():
    gh = read_local_gh_config()
    worker_url = (gh.get('worker_url') or '').strip().rstrip('/')
    master_secret = (gh.get('master_secret') or '').strip()
    if not worker_url or not master_secret:
        return jsonify({"status": "error", "message": "Falta configurar el Worker."}), 400
    try:
        req = urllib.request.Request(
            f"{worker_url}/stats/reset",
            data=b"{}",
            headers={
                "X-Admin-Secret": master_secret,
                "Content-Type": "application/json",
                "User-Agent": "CeroComisionAdmin/1.0"
            },
            method="POST"
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            resp.read()
        return jsonify({"status": "ok"})
    except Exception as e:
        return jsonify({"status": "error", "message": f"No se pudieron reiniciar las estadísticas: {e}"}), 502

@app.route('/api/git-push', methods=['POST'])
def git_push():
    try:
        subprocess.run(["git", "add", "."], cwd=BASE_DIR, check=True, capture_output=True, text=True)
        # Check if there are changes to commit
        status = subprocess.run(["git", "status", "--porcelain"], cwd=BASE_DIR, capture_output=True, text=True)
        if status.stdout.strip():
            subprocess.run(["git", "commit", "-m", "Actualizar catalogo desde el admin panel"], cwd=BASE_DIR, check=True, capture_output=True, text=True)
        
        # Siempre hacemos un pull --rebase primero por si hay cambios en GitHub
        subprocess.run(["git", "pull", "--rebase"], cwd=BASE_DIR, check=True, capture_output=True, text=True)
        
        # Hacemos el push
        subprocess.run(["git", "push"], cwd=BASE_DIR, check=True, capture_output=True, text=True)
        
        return jsonify({"message": "Exito"})
    except subprocess.CalledProcessError as e:
        detalle = (e.stderr or e.stdout or str(e)).strip()
        return jsonify({"message": f"Error al ejecutar git:\n{detalle}"}), 500

if __name__ == '__main__':
    # Usamos puerto 5005 para no chocar con el puerto 5000 de tu app YT-Downloader
    app.run(debug=True, port=5005)
