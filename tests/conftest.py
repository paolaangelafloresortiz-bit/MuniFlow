import io
import re

import pytest
from pypdf import PdfWriter
from werkzeug.security import generate_password_hash

from app import create_app
from app.commands import demo_pdf, initialize
from app.models import Area, User, db

PASSWORD = 'Prueba municipal ficticia 2026'


@pytest.fixture
def app(tmp_path):
    messages = []

    def mail(email, code, subject, plain, html):
        messages.append((email, code, subject, plain, html))
        return True

    application = create_app({
        'TESTING': True,
        'SECRET_KEY': 'clave-exclusiva-para-pruebas-ficticias',
        'SQLALCHEMY_DATABASE_URI': f'sqlite:///{(tmp_path / "test.sqlite3").as_posix()}',
        'STORAGE': tmp_path / 'privado',
        'TEST_MAIL_SENDER': mail,
        'MAIL_MODE': 'real',
        'DEMO_PASSWORD': PASSWORD,
    })
    application.extensions['messages'] = messages
    with application.app_context():
        initialize()
        areas = db.session.scalars(db.select(Area).order_by(Area.id)).all()
        password_hash = generate_password_hash(PASSWORD)
        for index, (username, role, area) in enumerate([
            ('adminprueba', 'administrador', None), ('agenteuno', 'trabajador', areas[0]),
            ('agentedos', 'trabajador', areas[1]), ('vecinouno', 'ciudadano', None),
            ('vecinodos', 'ciudadano', None)
        ], start=1):
            db.session.add(User(names='Persona', surnames='Ejemplo', email=f'{username}@example.com',
                                username=username, dni=f'00000{index:03}', role=role, area=area,
                                password_hash=password_hash))
        db.session.commit()
    return application


def csrf(client):
    response = client.get('/proyecto', headers={'Sec-Fetch-Dest': 'empty'})
    return re.search(rb'<meta name="csrf-token" content="([^"]+)">', response.data)[1].decode()


def post(client, path, **fields):
    return client.post(path, data={'csrf_token': csrf(client), **fields})


def login(client, app, username):
    response = post(client, '/acceso', email=f'{username}@example.com', password=PASSWORD)
    assert response.status_code == 302 and response.location.endswith('/verificar')
    code = app.extensions['messages'][-1][1]
    response = post(client, '/verificar', action='verify', code=code)
    assert response.status_code == 302 and response.location == '/'
    return client


@pytest.fixture
def clients(app):
    return {key: login(app.test_client(), app, user) for key, user in (
        ('admin', 'adminprueba'), ('worker', 'agenteuno'), ('other_worker', 'agentedos'),
        ('citizen', 'vecinouno'), ('other_citizen', 'vecinodos'),
    )}


def valid_pdf(name='curriculo.pdf'):
    return io.BytesIO(demo_pdf(1)), name


def blank_pdf(encrypted=False):
    writer = PdfWriter()
    writer.add_blank_page(width=200, height=200)
    if encrypted:
        writer.encrypt('Clave PDF de prueba')
    data = io.BytesIO()
    writer.write(data)
    data.seek(0)
    return data, 'documento.pdf'
