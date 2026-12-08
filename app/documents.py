import io
import re
import secrets
import warnings
from pathlib import Path

from flask import abort, current_app, send_file
from PIL import Image, ImageOps
from pypdf import PdfReader

from .curricular import extract_curriculum
from .ml import classify, model_warning

PDF_LIMIT = 10 * 1024**2
PHOTO_LIMIT = 2 * 1024**2
MANUAL = 'Revisión manual necesaria'


def storage_path(key):
    return Path(current_app.config['STORAGE']) / key


def store(content, suffix):
    key = f'{secrets.token_hex(24)}.{suffix}'
    destination = storage_path(key)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with destination.open('xb') as target:
        target.write(content)
    return key


def discard(key):
    if key:
        storage_path(key).unlink(missing_ok=True)


def clean_filename(name):
    name = name.replace('\\', '/').split('/')[-1]
    return re.sub(r'[\x00-\x1f\x7f]', '_', name)[:200]


def save_pdf(upload, allow_encrypted=False):
    if not upload or Path(upload.filename or '').suffix.lower() != '.pdf':
        raise ValueError('Selecciona un archivo PDF.')
    data = upload.stream.read(PDF_LIMIT + 1)
    if len(data) > PDF_LIMIT:
        raise ValueError('El PDF supera el máximo de 10 MB.')
    if not data.startswith(b'%PDF-') or not data.rstrip().endswith(b'%%EOF'):
        raise ValueError('El archivo no tiene una estructura PDF válida.')
    try:
        reader = PdfReader(io.BytesIO(data), strict=True)
        encrypted = reader.is_encrypted
        valid = (encrypted and allow_encrypted and '/Root' in reader.trailer) or (
            not encrypted and reader.root_object.get('/Pages') is not None
            and int(reader.root_object['/Pages']['/Count']) > 0
        )
    except Exception:
        valid = False
    if not valid:
        raise ValueError('El PDF es inválido o está cifrado.')
    return clean_filename(upload.filename), store(data, 'pdf')


def analyze(document):
    document.analysis = MANUAL
    document.fragments = []
    try:
        extracted = extract_curriculum(storage_path(document.key))
        if sum(len(fragment['text']) for fragment in extracted.fragments) >= 30:
            document.fragments = classify(extracted.fragments)
            document.analysis = 'Análisis parcial' if extracted.partial else 'Analizado'
    except Exception as error:
        model_warning('curricular', error)


def save_photo(upload):
    formats = {'.jpg': 'JPEG', '.jpeg': 'JPEG', '.png': 'PNG', '.webp': 'WEBP'}
    fmt = formats.get(Path(upload.filename or '').suffix.lower())
    data = upload.stream.read(PHOTO_LIMIT + 1)
    if len(data) > PHOTO_LIMIT or not fmt:
        raise ValueError('Usa una fotografía JPEG, PNG o WebP de hasta 2 MB.')
    try:
        with warnings.catch_warnings():
            warnings.simplefilter('error', Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(data), formats=[fmt]) as original:
                if original.width * original.height > 16_000_000:
                    raise ValueError('La fotografía supera el máximo de 16 megapíxeles.')
                image = ImageOps.exif_transpose(original).convert('RGB')
                image.thumbnail((384, 384))
                clean = Image.new('RGB', image.size)
                clean.paste(image)
                output = io.BytesIO()
                clean.save(output, format='JPEG', quality=86)
    except (OSError, Image.DecompressionBombError, Image.DecompressionBombWarning):
        raise ValueError('La fotografía no se pudo procesar.') from None
    return store(output.getvalue(), 'jpg')


def serve(key, name, mime, attachment=True):
    if not key or not storage_path(key).is_file():
        abort(404)
    try:
        return send_file(storage_path(key), download_name=name, mimetype=mime, as_attachment=attachment)
    except FileNotFoundError:
        abort(404)
