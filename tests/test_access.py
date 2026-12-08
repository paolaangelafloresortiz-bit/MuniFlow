import io
import json
import logging
from urllib.error import HTTPError

from PIL import Image
from sqlalchemy import select
from werkzeug.security import check_password_hash

from app import auth, mail
from app.models import Challenge, LoginSession, User, db
from conftest import PASSWORD, csrf, login, post


def test_health_schema_and_templates(app):
    client = app.test_client()
    assert client.get('/health').json == {'sqlite': True, 'status': 'ok'}
    assert client.get('/acceso').status_code == 200
    assert client.get('/').location.endswith('/acceso')
    assert client.get('/proyecto').status_code == 200
    assert client.get('/health', base_url='http://externo.example').status_code == 400
    for template in app.jinja_env.list_templates():
        app.jinja_env.get_template(template)


def test_registration_validation_and_duplicates(app):
    client = app.test_client()
    fields = dict(names='Érika', surnames="Nuñez O’Campo", dni='00104780', phone='999000001',
                  username='cuenta_nueva', password=PASSWORD, email='  NUEVA@Example.COM ')
    page = client.get('/registro').get_data(as_text=True)
    assert '<legend>Datos personales</legend>' in page and '<legend>Datos de acceso</legend>' in page
    assert 'aria-describedby="email-hint"' in page
    assert post(client, '/registro', **{**fields, 'dni': '１２３４５６７８'}).status_code == 200
    assert post(client, '/registro', **{**fields, 'phone': '800000001'}).status_code == 200
    assert post(client, '/registro', **{**fields, 'names': '123'}).status_code == 200
    assert post(client, '/registro', **{**fields, 'password': 'corta'}).status_code == 200
    assert post(client, '/registro', **fields).location.endswith('/acceso')
    duplicate = post(client, '/registro', **fields)
    assert duplicate.status_code == 200 and b'ya est' in duplicate.data
    with app.app_context():
        user = db.session.scalar(select(User).where(User.email == 'nueva@example.com'))
        assert user.dni == '00104780'
        assert check_password_hash(user.password_hash, PASSWORD)
        assert user.role == 'ciudadano'


def test_csrf_required(app):
    client = app.test_client()
    assert client.post('/acceso', data={'email': 'vecinouno@example.com', 'password': PASSWORD}).status_code == 400
    assert not app.extensions['messages']
    login(client, app, 'vecinouno')
    assert client.get('/salir').status_code == 405
    assert client.post('/salir').status_code == 400
    assert post(client, '/salir').location.endswith('/acceso')


def test_otp_consumed_and_stored_as_hmac(app):
    client = app.test_client()
    response = post(client, '/acceso', email='vecinouno@example.com', password=PASSWORD)
    assert response.location == '/verificar'
    assert client.get('/').location == '/acceso'
    address, code, subject, plain, html = app.extensions['messages'][-1]
    assert len(code) == 6 and code.isascii() and code.isdigit()
    assert address == 'vecinouno@example.com'
    assert subject == 'Tu acceso seguro a MuniFlow'
    assert code in plain and code in html
    assert 'cinco minutos' in plain and 'cinco minutos' in html
    assert 'Código de seguridad' in html and 'Municipalidad Provincial de Yau' in html
    with app.app_context():
        record = db.session.scalar(select(Challenge))
        assert len(record.digest) == 64 and record.digest != code
        assert db.session.scalar(select(LoginSession)) is None
    assert post(client, '/verificar', action='verify', code=code).location == '/'
    assert client.get('/').status_code == 200
    post(client, '/salir')
    assert post(client, '/verificar', action='verify', code=code).location == '/acceso'
    with app.app_context():
        assert db.session.scalar(select(Challenge)) is None
        assert db.session.scalar(select(LoginSession)) is None


def test_otp_resend_invalidates_old_code_and_preserves_attempts(app, monkeypatch):
    clock = [2_000_000_000]
    monkeypatch.setattr(auth, 'now', lambda: clock[0])
    client = app.test_client()
    post(client, '/acceso', email='vecinouno@example.com', password=PASSWORD)
    previous = app.extensions['messages'][-1][1]
    wrong = '000000' if previous != '000000' else '111111'
    post(client, '/verificar', action='verify', code=wrong)
    post(client, '/verificar', action='resend')
    assert len(app.extensions['messages']) == 1

    # Dos entregas distintas con valores deterministas para verificar la invalidación.
    replacement = (int(previous) + 1) % 1_000_000
    monkeypatch.setattr(auth.secrets, 'randbelow', lambda _: replacement)
    clock[0] += 30
    post(client, '/verificar', action='resend')
    new = app.extensions['messages'][-1][1]
    assert previous != new
    post(client, '/verificar', action='verify', code=previous)
    post(client, '/verificar', action='verify', code=previous)
    assert post(client, '/verificar', action='verify', code=new).location == '/verificar'
    assert client.get('/').location == '/acceso'
    with app.app_context():
        challenge = db.session.scalar(select(Challenge))
        assert challenge.attempts == 3 and challenge.resends == 1
        assert challenge.digest is None and challenge.locked_until == clock[0] + 300
    other = app.test_client()
    assert post(other, '/acceso', email='vecinouno@example.com', password=PASSWORD).status_code == 200
    clock[0] += 300
    assert post(other, '/acceso', email='vecinouno@example.com', password=PASSWORD).location == '/verificar'


def test_expiration_and_resend_limit(app, monkeypatch):
    clock = [2_000_000_000]
    monkeypatch.setattr(auth, 'now', lambda: clock[0])
    client = app.test_client()
    post(client, '/acceso', email='vecinouno@example.com', password=PASSWORD)
    code = app.extensions['messages'][-1][1]
    clock[0] += 300
    assert post(client, '/verificar', action='verify', code=code).location == '/verificar'
    for _ in range(4):
        clock[0] += 30
        post(client, '/verificar', action='resend')
    assert len(app.extensions['messages']) == 4
    clock[0] += 481
    assert post(client, '/verificar', action='verify', code=code).location == '/acceso'


def test_provider_failure_keeps_access_closed(app):
    app.config['TEST_MAIL_SENDER'] = lambda *args: False
    client = app.test_client()
    post(client, '/acceso', email='vecinouno@example.com', password=PASSWORD)
    page = client.get('/verificar')
    assert 'No pudimos enviar el código' in page.get_data(as_text=True)
    assert client.get('/').location == '/acceso'
    with app.app_context():
        assert db.session.scalar(select(Challenge)).digest is None


def test_login_retries_failed_first_delivery_without_resetting_limits(app, monkeypatch):
    clock = [2_000_000_000]
    monkeypatch.setattr(auth, 'now', lambda: clock[0])
    sender = app.config['TEST_MAIL_SENDER']
    rejected = []

    def reject(*args):
        rejected.append(True)
        return False

    app.config['TEST_MAIL_SENDER'] = reject
    client = app.test_client()
    login_fields = dict(email='vecinouno@example.com', password=PASSWORD)
    assert post(client, '/acceso', **login_fields).location == '/verificar'
    assert post(client, '/acceso', **login_fields).location == '/verificar'
    assert len(rejected) == 1
    assert 'Espera' in client.get('/verificar').get_data(as_text=True)
    with app.app_context():
        token = db.session.scalar(select(Challenge)).token

    clock[0] += 30
    app.config['TEST_MAIL_SENDER'] = sender
    assert post(client, '/acceso', **login_fields).location == '/verificar'
    code = app.extensions['messages'][-1][1]
    assert post(client, '/acceso', **login_fields).location == '/verificar'
    assert len(app.extensions['messages']) == 1
    with app.app_context():
        challenge = db.session.get(Challenge, token)
        assert challenge.resends == 1 and challenge.attempts == 0
        assert challenge.digest and challenge.digest != code
        assert db.session.scalar(select(LoginSession)) is None
    assert post(client, '/verificar', action='verify', code=code).location == '/'


def test_failed_delivery_retries_share_the_resend_limit(app, monkeypatch):
    clock = [2_000_000_000]
    monkeypatch.setattr(auth, 'now', lambda: clock[0])
    attempted = []
    app.config['TEST_MAIL_SENDER'] = lambda *args: bool(attempted.append(True))
    client = app.test_client()
    login_fields = dict(email='vecinouno@example.com', password=PASSWORD)
    post(client, '/acceso', **login_fields)
    for _ in range(3):
        clock[0] += 30
        post(client, '/acceso', **login_fields)
    clock[0] += 30
    post(client, '/verificar', action='resend')
    assert 'Alcanzaste el límite' in client.get('/verificar').get_data(as_text=True)
    assert len(attempted) == 4
    with app.app_context():
        challenge = db.session.scalar(select(Challenge))
        assert challenge.resends == 3 and challenge.digest is None
        assert db.session.scalar(select(LoginSession)) is None


def test_mailjet_http_path_commits_only_accepted_code_and_hides_details(app, monkeypatch, caplog):
    clock = [2_000_000_000]
    monkeypatch.setattr(auth, 'now', lambda: clock[0])
    app.config.update(TESTING=False, MAIL_PROVIDER='mailjet', MAIL_MODE='real', MAILJET_API_URL=mail.MAILJET_URL,
                      MAILJET_API_KEY='llave-ficticia', MAILJET_SECRET_KEY='clave-ficticia',
                      MAILJET_FROM_EMAIL='remitente@example.com')
    calls = []

    class StubOpener:
        def open(self, request, timeout):
            assert request.full_url == mail.MAILJET_URL
            assert request.get_header('Authorization').startswith('Basic ')
            assert timeout > 0
            message = json.loads(request.data)['Messages'][0]
            assert message['To'] == [{'Email': 'vecinouno@example.com'}]
            assert message['Subject'] == mail.SUBJECT
            calls.append(message)
            if len(calls) == 1:
                raise HTTPError(request.full_url, 401, 'detalle privado ficticio', {}, None)
            return io.BytesIO(b'{"Messages":[{"Status":"success"}]}')

    monkeypatch.setattr(mail, 'build_opener', lambda _: StubOpener())
    caplog.set_level(logging.INFO)
    client = app.test_client()
    assert post(client, '/acceso', email='vecinouno@example.com', password=PASSWORD).location == '/verificar'
    with app.app_context():
        assert db.session.scalar(select(Challenge)).digest is None
    clock[0] += 30
    assert post(client, '/verificar', action='resend').location == '/verificar'
    code = next(line for line in calls[-1]['TextPart'].splitlines() if line.isdigit())
    assert post(client, '/verificar', action='verify', code=code).location == '/'
    assert 'HTTP=401' in caplog.text and 'Mailjet aceptó' in caplog.text
    for private in (code, 'llave-ficticia', 'clave-ficticia', 'detalle privado ficticio', 'vecinouno@example.com'):
        assert private not in caplog.text


def test_passive_requests_do_not_extend_inactivity_timeout(app, monkeypatch):
    clock = [2_000_000_000]
    monkeypatch.setattr(auth, 'now', lambda: clock[0])
    client = login(app.test_client(), app, 'vecinouno')
    clock[0] += 899
    passive = client.get('/notificaciones/contador')
    assert passive.json['deadline'] == 2_000_000_900
    assert client.get('/static/logo.svg').status_code == 200
    clock[0] += 1
    assert client.get('/notificaciones/contador').status_code == 401
    assert client.get('/').location == '/acceso'

def test_activity_keeps_session_and_form_tokens_current_for_over_an_hour(app, monkeypatch):
    from itsdangerous import TimestampSigner

    clock = [2_000_000_000]
    monkeypatch.setattr(auth, 'now', lambda: clock[0])
    monkeypatch.setattr(TimestampSigner, 'get_timestamp', lambda self: clock[0])
    client = login(app.test_client(), app, 'vecinouno')
    initial_token = csrf(client)
    for _ in range(6):
        clock[0] += 750
        passive = client.get('/notificaciones/contador').json
        response = client.post('/sesion/actividad', headers={'X-CSRFToken': passive['csrf']})
        assert response.status_code == 200 and response.json['deadline'] == clock[0] + 900
    assert client.post('/sesion/actividad', headers={'X-CSRFToken': initial_token}).status_code == 400
    clock[0] += 900
    assert client.get('/notificaciones/contador').status_code == 401


def test_profile_photo_and_password_revoke_sessions(app, clients):
    client = clients['citizen']
    second = login(app.test_client(), app, 'vecinouno')
    picture = io.BytesIO()
    Image.new('RGB', (900, 500), '#abcdef').save(picture, 'PNG', exif=b'Exif\0\0')
    picture.seek(0)
    response = post(client, '/perfil', action='profile', names='País', surnames='Ejemplo',
                    username='vecinouno', phone='999000001', photo=(picture, 'foto.png'), dni='12345678')
    assert response.location == '/perfil'
    result = client.get('/perfil/foto')
    assert result.status_code == 200
    with Image.open(io.BytesIO(result.data)) as converted:
        assert converted.width == 384 and not converted.getexif()
    assert clients['other_citizen'].get('/perfil/foto').status_code == 404
    with app.app_context():
        assert db.session.scalar(select(User.dni).where(User.username == 'vecinouno')) == '00000004'

    token = csrf(client)
    response = post(client, '/perfil', action='password', **{
        'password-csrf_token': token, 'password-current': PASSWORD, 'password-password': 'Una clave ficticia diferente'
    })
    assert response.location == '/acceso'
    assert second.get('/').location == '/acceso'


def test_deactivation_revokes_server_session(app, clients):
    with app.app_context():
        identifier = db.session.scalar(select(User.id).where(User.username == 'vecinouno'))
    target = f'/administracion/catalogo/usuarios/{identifier}/estado'
    assert post(clients['worker'], target).status_code == 403
    assert post(clients['admin'], target).status_code == 302
    assert clients['citizen'].get('/notificaciones/contador').status_code == 401
    assert clients['citizen'].get('/').location == '/acceso'


def test_cli_creates_an_admin_with_a_hidden_password(app):
    inputs = '\n'.join(('Persona', 'Ejemplo', '12340000', 'OTRA@example.com', 'otra_admin', PASSWORD, PASSWORD, ''))
    result = app.test_cli_runner().invoke(args=['create-admin'], input=inputs)
    assert result.exit_code == 0, result.output
    assert PASSWORD not in result.output
    with app.app_context():
        user = db.session.scalar(select(User).where(User.email == 'otra@example.com'))
        assert user.dni == '12340000' and user.role == 'administrador'
        assert check_password_hash(user.password_hash, PASSWORD)
