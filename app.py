import os
import uuid
import time
import json
import shutil
from pathlib import Path
from flask import Flask, render_template, request, jsonify, send_from_directory, abort
from werkzeug.utils import secure_filename

BASE_DIR = Path(__file__).resolve().parent
UPLOAD_DIR = BASE_DIR / 'uploads'
CHUNK_DIR = UPLOAD_DIR / '.chunks'
UPLOAD_DIR.mkdir(exist_ok=True)
CHUNK_DIR.mkdir(exist_ok=True)

# Total file size limit. Default 5GB. Change with: set MAX_FILE_GB=10
MAX_FILE_GB = int(os.getenv('MAX_FILE_GB', '5'))
MAX_FILE_BYTES = MAX_FILE_GB * 1024 * 1024 * 1024

# Per HTTP request/chunk limit. Browser sends 8MB chunks by default.
MAX_CHUNK_MB = int(os.getenv('MAX_CHUNK_MB', '32'))

app = Flask(__name__)
app.config['MAX_CONTENT_LENGTH'] = MAX_CHUNK_MB * 1024 * 1024

# In-memory index. If server restarts, old uploaded files remain on disk but list resets.
FILES = {}
UPLOADS = {}


def clean_room(room: str) -> str:
    room = ''.join(c for c in room.strip().lower() if c.isalnum() or c in ['-', '_'])
    return room[:40] or 'default'


def public_record(record):
    return {k: record[k] for k in ['id', 'room', 'name', 'size', 'created_at', 'download_url']}


@app.route('/')
def home():
    return render_template('index.html')


@app.route('/room/<room>')
def room(room):
    return render_template('room.html', room=clean_room(room), max_file_gb=MAX_FILE_GB, max_chunk_mb=MAX_CHUNK_MB)


@app.route('/api/files/<room>')
def list_files(room):
    room = clean_room(room)
    items = [public_record(f) for f in FILES.values() if f['room'] == room]
    items.sort(key=lambda x: x['created_at'], reverse=True)
    return jsonify(items)


@app.route('/api/upload/init/<room>', methods=['POST'])
def upload_init(room):
    room = clean_room(room)
    data = request.get_json(force=True)
    filename = secure_filename(data.get('name', 'file')) or 'file'
    size = int(data.get('size', 0))
    chunks = int(data.get('chunks', 0))
    if size <= 0 or chunks <= 0:
        return jsonify({'error': 'Invalid upload info'}), 400
    if size > MAX_FILE_BYTES:
        return jsonify({'error': f'File too large. Max {MAX_FILE_GB}GB'}), 413

    upload_id = uuid.uuid4().hex
    temp_dir = CHUNK_DIR / upload_id
    temp_dir.mkdir(parents=True, exist_ok=True)
    UPLOADS[upload_id] = {
        'room': room,
        'name': filename,
        'size': size,
        'chunks': chunks,
        'received': set(),
        'temp_dir': str(temp_dir),
        'created_at': int(time.time())
    }
    (temp_dir / 'meta.json').write_text(json.dumps({**UPLOADS[upload_id], 'received': []}), encoding='utf-8')
    return jsonify({'upload_id': upload_id})


@app.route('/api/upload/chunk/<upload_id>', methods=['POST'])
def upload_chunk(upload_id):
    info = UPLOADS.get(upload_id)
    if not info:
        return jsonify({'error': 'Upload not found'}), 404
    if 'chunk' not in request.files:
        return jsonify({'error': 'No chunk'}), 400
    index = int(request.form.get('index', -1))
    if index < 0 or index >= info['chunks']:
        return jsonify({'error': 'Bad chunk index'}), 400

    temp_dir = Path(info['temp_dir'])
    request.files['chunk'].save(temp_dir / f'{index}.part')
    info['received'].add(index)
    return jsonify({'ok': True, 'received': len(info['received']), 'chunks': info['chunks']})


@app.route('/api/upload/complete/<upload_id>', methods=['POST'])
def upload_complete(upload_id):
    info = UPLOADS.get(upload_id)
    if not info:
        return jsonify({'error': 'Upload not found'}), 404
    if len(info['received']) != info['chunks']:
        return jsonify({'error': 'Missing chunks', 'received': len(info['received']), 'chunks': info['chunks']}), 400

    room = info['room']
    room_dir = UPLOAD_DIR / room
    room_dir.mkdir(exist_ok=True)
    file_id = uuid.uuid4().hex
    saved_name = f'{file_id}_{info["name"]}'
    final_path = room_dir / saved_name
    temp_dir = Path(info['temp_dir'])

    with open(final_path, 'wb') as out:
        for i in range(info['chunks']):
            part = temp_dir / f'{i}.part'
            with open(part, 'rb') as src:
                shutil.copyfileobj(src, out, length=1024 * 1024)

    actual_size = final_path.stat().st_size
    shutil.rmtree(temp_dir, ignore_errors=True)
    UPLOADS.pop(upload_id, None)

    record = {
        'id': file_id,
        'room': room,
        'name': info['name'],
        'size': actual_size,
        'created_at': int(time.time()),
        'download_url': f'/download/{room}/{file_id}',
        'saved_name': saved_name
    }
    FILES[file_id] = record
    return jsonify({'uploaded': public_record(record)})


@app.route('/download/<room>/<file_id>')
def download(room, file_id):
    room = clean_room(room)
    record = FILES.get(file_id)
    if not record or record['room'] != room:
        abort(404)
    return send_from_directory(UPLOAD_DIR / room, record['saved_name'], as_attachment=True, download_name=record['name'])


@app.route('/api/delete/<room>/<file_id>', methods=['DELETE'])
def delete_file(room, file_id):
    room = clean_room(room)
    record = FILES.get(file_id)
    if not record or record['room'] != room:
        return jsonify({'error': 'Not found'}), 404
    try:
        (UPLOAD_DIR / room / record['saved_name']).unlink(missing_ok=True)
    finally:
        FILES.pop(file_id, None)
    return jsonify({'ok': True})


if __name__ == '__main__':
    app.run(host='0.0.0.0', port=int(os.getenv('PORT', '5000')), debug=True)
