import os
import json
import time
import base64
import hashlib
import threading
import urllib.request
import urllib.parse
import urllib.error
from flask import Flask, render_template, request, jsonify, redirect, url_for, send_from_directory
from werkzeug.utils import secure_filename

app = Flask(__name__)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
JSON_FILE = os.path.join(BASE_DIR, 'productos.json')
CATS_FILE = os.path.join(BASE_DIR, 'categorias.json')
CONFIG_FILE = os.path.join(BASE_DIR, 'config_vendedor.json')
PUBLISH_STATE_FILE = os.path.join(BASE_DIR, '.last_publish.json')
IMAGE_DIR = os.path.join(BASE_DIR, 'imagenes')

PUBLISH_COOLDOWN_SECONDS = 60
PUBLISH_LOCK = threading.Lock()

os.makedirs(IMAGE_DIR, exist_ok=True)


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


def read_categorias():
    if not os.path.exists(CATS_FILE):
        return sorted(["Accesorios PC", "Diecast", "Figuras", "Kits Plásticos", "Libros", "Posters"], key=str.lower)
    with open(CATS_FILE, 'r', encoding='utf-8') as f:
        cats = json.load(f)
        return sorted(cats, key=str.lower)


def write_categorias(data):
    with open(CATS_FILE, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def github_api_request(method, url, token, payload=None):
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "TiendaRusticaKitVendedor/1.0",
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


def sync_from_github_if_needed(force=False):
    """Si el catálogo local está vacío (o force=True), baja productos.json y fotos desde GitHub."""
    cfg = read_config()
    owner = (cfg.get('github_owner') or '').strip()
    repo = (cfg.get('github_repo') or '').strip()
    branch = (cfg.get('github_branch') or 'main').strip()
    carpeta = (cfg.get('carpeta') or '').strip().strip('/')
    token = (cfg.get('github_token') or '').strip()

    if not owner or not repo or not token:
        return False

    local_prods = read_json()
    if local_prods and not force:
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

        # Bajar imágenes que falten en local
        for p in remote_prods:
            for img in (p.get('imagenes') or []):
                if not img:
                    continue
                local_img = os.path.join(IMAGE_DIR, img)
                if not os.path.exists(local_img):
                    try:
                        img_meta = github_get_file_meta(owner, repo, branch, f"{prefix}imagenes/{img}", token)
                        if img_meta and img_meta.get('download_url'):
                            req = urllib.request.Request(img_meta['download_url'], headers={"User-Agent": "TiendaRusticaKitVendedor/1.0"})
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
    categorias = read_categorias()
    config = read_config()
    vendedor_nombre = config.get('nombre', 'Vendedor')
    ultimo_producto = productos[-1] if productos else None
    return render_template(
        'admin.html',
        productos=productos,
        categorias=categorias,
        vendedor_nombre=vendedor_nombre,
        ultimo_producto=ultimo_producto,
    )


@app.route('/imagenes/<filename>')
def serve_image(filename):
    return send_from_directory(IMAGE_DIR, filename)


@app.route('/api/categorias', methods=['POST'])
def add_categoria():
    nueva = request.json.get('categoria', '').strip().title()
    if nueva:
        cats = read_categorias()
        if nueva not in cats:
            cats.append(nueva)
            write_categorias(cats)
    return jsonify({"status": "ok"})


@app.route('/api/productos', methods=['POST'])
def add_producto():
    titulo = request.form.get('titulo', '').strip()
    categoria = request.form.get('categoria', '').strip().title()
    precio = request.form.get('precio', '').strip()
    descripcion = request.form.get('descripcion', '').strip()
    estado = request.form.get('estado', 'Disponible').strip()
    condicion = request.form.get('condicion', '').strip()
    detalles = request.form.get('detalles', '').strip()

    files = request.files.getlist('imagenes')
    saved_images = []

    for file in files:
        if file and file.filename:
            filename = secure_filename(file.filename)
            file_path = os.path.join(IMAGE_DIR, filename)
            file.save(file_path)
            saved_images.append(filename)

    productos = read_json()
    now_ts = int(time.time())
    new_id = str(now_ts)

    nuevo_producto = {
        "id": new_id,
        "creado_en": now_ts,
        "titulo": titulo,
        "categoria": categoria,
        "precio": precio,
        "estado": estado,
        "condicion": condicion,
        "descripcion": descripcion,
        "detalles": detalles,
        "imagenes": saved_images,
    }

    productos.append(nuevo_producto)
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
    write_json(productos)
    return redirect(url_for('index'))


@app.route('/edit/<prod_id>')
def edit_producto(prod_id):
    productos = read_json()
    producto = next((p for p in productos if str(p.get('id')) == str(prod_id)), None)
    categorias = read_categorias()
    if producto:
        return render_template('edit.html', producto=producto, categorias=categorias)
    return redirect(url_for('index'))


@app.route('/api/productos/edit/<prod_id>', methods=['POST'])
def update_producto(prod_id):
    productos = read_json()

    for p in productos:
        if str(p.get('id')) == str(prod_id):
            p['titulo'] = request.form.get('titulo', '').strip()
            p['categoria'] = request.form.get('categoria', '').strip().title()
            p['precio'] = request.form.get('precio', '').strip()
            p['descripcion'] = request.form.get('descripcion', '').strip()
            p['estado'] = request.form.get('estado', 'Disponible').strip()
            p['condicion'] = request.form.get('condicion', '').strip()
            p['detalles'] = request.form.get('detalles', '').strip()

            files = request.files.getlist('imagenes')
            saved_images = []

            for file in files:
                if file and file.filename:
                    filename = secure_filename(file.filename)
                    file_path = os.path.join(IMAGE_DIR, filename)
                    file.save(file_path)
                    saved_images.append(filename)

            keep_existing = request.form.get('mantener_imagenes') == 'on'
            if saved_images:
                if keep_existing:
                    p['imagenes'] = p.get('imagenes', []) + saved_images
                else:
                    p['imagenes'] = saved_images
            break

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
        owner = (cfg.get('github_owner') or '').strip()
        repo = (cfg.get('github_repo') or '').strip()
        branch = (cfg.get('github_branch') or 'main').strip()
        carpeta = (cfg.get('carpeta') or '').strip().strip('/')
        token = (cfg.get('github_token') or '').strip()
        nombre = cfg.get('nombre', 'Vendedor')

        if not owner or not repo or not token:
            return jsonify({
                "message": "Falta el archivo config_vendedor.json con los datos de publicación. Pedile a Ricky que te reenvíe el Kit."
            }), 400

        productos = read_json()
        current_hash = compute_catalog_hash(productos)
        pub_state = read_publish_state()

        # 1. Evitar commits vacíos si no cambió nada desde la última publicación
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

        prefix = f"{carpeta}/" if carpeta else ""

        # 3. Subir imágenes nuevas referenciadas en productos.json
        uploaded_imgs = 0
        referenced_imgs = []
        for p in productos:
            for img in (p.get('imagenes') or []):
                if img and img not in referenced_imgs:
                    referenced_imgs.append(img)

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

        # 4. Subir productos.json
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
        if e.code in (401, 403):
            return jsonify({"message": "Tu acceso fue desactivado o el token expiró. Consultá con Ricky."}), 403
        return jsonify({"message": f"Error al publicar en GitHub (HTTP {e.code})."}), 500
    except Exception as e:
        return jsonify({"message": f"Error de conexión al publicar: {e}"}), 500
    finally:
        PUBLISH_LOCK.release()


if __name__ == '__main__':
    app.run(debug=True, port=5006)
