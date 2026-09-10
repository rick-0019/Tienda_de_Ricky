import os
import json
import subprocess
import time
from flask import Flask, render_template, request, jsonify, redirect, url_for
from werkzeug.utils import secure_filename

app = Flask(__name__)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
JSON_FILE = os.path.join(BASE_DIR, 'productos.json')
CATS_FILE = os.path.join(BASE_DIR, 'categorias.json')
IMAGE_DIR = os.path.join(BASE_DIR, 'imagenes')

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
        return sorted(["Kits Plásticos", "Libros", "Figuras", "Diecast"])
    with open(CATS_FILE, 'r', encoding='utf-8') as f:
        cats = json.load(f)
        return sorted(cats, key=str.lower)

def write_categorias(data):
    with open(CATS_FILE, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=2)

@app.route('/')
def index():
    productos = read_json()
    categorias = read_categorias()
    ultimo_producto = productos[-1] if productos else None
    return render_template('admin.html', productos=productos, categorias=categorias, ultimo_producto=ultimo_producto)

@app.route('/imagenes/<filename>')
def serve_image(filename):
    from flask import send_from_directory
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
    titulo = request.form.get('titulo')
    # Capitalizamos la primera letra de cada palabra para que se vea bien como categoría
    categoria = request.form.get('categoria').strip().title()
    precio = request.form.get('precio')
    descripcion = request.form.get('descripcion')
    
    files = request.files.getlist('imagenes')
    saved_images = []
    
    for file in files:
        if file and file.filename:
            # Reemplazamos espacios por guiones para que sea seguro en web,
            # pero mantenemos los nombres simples.
            filename = secure_filename(file.filename)
            file_path = os.path.join(IMAGE_DIR, filename)
            file.save(file_path)
            saved_images.append(filename)
            
    productos = read_json()
    new_id = str(int(time.time()))
    
    nuevo_producto = {
        "id": new_id,
        "titulo": titulo,
        "categoria": categoria,
        "precio": precio,
        "descripcion": descripcion,
        "imagenes": saved_images
    }
    
    productos.append(nuevo_producto)
    write_json(productos)
    return redirect(url_for('index'))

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
            p['titulo'] = request.form.get('titulo')
            p['categoria'] = request.form.get('categoria').strip().title()
            p['precio'] = request.form.get('precio')
            p['descripcion'] = request.form.get('descripcion')
            
            files = request.files.getlist('imagenes')
            saved_images = []
            
            for file in files:
                if file and file.filename:
                    filename = secure_filename(file.filename)
                    file_path = os.path.join(IMAGE_DIR, filename)
                    file.save(file_path)
                    saved_images.append(filename)
            
            # Si subió imágenes nuevas, reemplazamos. Si no, mantenemos las viejas.
            if saved_images:
                p['imagenes'] = saved_images
                
            break
            
    write_json(productos)
    return redirect(url_for('index'))

@app.route('/api/git-push', methods=['POST'])
def git_push():
    try:
        subprocess.run(["git", "add", "."], cwd=BASE_DIR, check=True)
        # Check if there are changes to commit
        status = subprocess.run(["git", "status", "--porcelain"], cwd=BASE_DIR, capture_output=True, text=True)
        if status.stdout.strip():
            subprocess.run(["git", "commit", "-m", "Actualizar catalogo desde el admin panel"], cwd=BASE_DIR, check=True)
        
        # Siempre hacemos un pull --rebase primero por si hay cambios en GitHub
        subprocess.run(["git", "pull", "--rebase"], cwd=BASE_DIR, check=True)
        
        # Hacemos el push
        subprocess.run(["git", "push"], cwd=BASE_DIR, check=True)
        
        return jsonify({"message": "Exito"})
    except subprocess.CalledProcessError as e:
        return jsonify({"message": f"Error al ejecutar git: {e}"}), 500

if __name__ == '__main__':
    # Usamos puerto 5005 para no chocar con el puerto 5000 de tu app YT-Downloader
    app.run(debug=True, port=5005)
