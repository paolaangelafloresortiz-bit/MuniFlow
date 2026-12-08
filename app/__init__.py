import secrets
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from dotenv import dotenv_values
from flask import Flask, g, render_template, request
from flask_login import LoginManager
from flask_wtf import CSRFProtect
from werkzeug.exceptions import SecurityError

from .models import db

ROOT = Path(__file__).resolve().parents[1]
LIMA = ZoneInfo('America/Lima')
login = LoginManager()
csrf = CSRFProtect()

DEFAULTS = {
    'MAIL_PROVIDER': 'mailjet', 'MAIL_MODE': 'real', 'MAILJET_API_KEY': '',
    'MAILJET_SECRET_KEY': '', 'MAILJET_FROM_EMAIL': '', 'MAILJET_FROM_NAME': 'MuniFlow',
    'MAILJET_API_URL': 'https://api.mailjet.com/v3.1/send', 'MAIL_TIMEOUT_SECONDS': 15,
    'OTP_LENGTH': 6, 'OTP_EXPIRATION_SECONDS': 300, 'OTP_RESEND_SECONDS': 30,
    'OTP_MAX_ATTEMPTS': 3, 'OTP_MAX_RESENDS': 3, 'OTP_LOCKOUT_SECONDS': 300,
    'OTP_FLOW_SECONDS': 900, 'SESSION_WARNING_SECONDS': 15,
}


def create_app(config=None):
    app = Flask(__name__, instance_path=str(ROOT / 'instance'))
    private = dotenv_values(ROOT / '.env', interpolate=False)
    key = private.get('MUNIFLOW_SECRET_KEY')
    app.config.from_mapping(
        SECRET_KEY=key or secrets.token_hex(32), SQLALCHEMY_DATABASE_URI='sqlite:///muniflow.sqlite3',
        STORAGE=Path(app.instance_path) / 'uploads', MAX_CONTENT_LENGTH=11 * 1024**2,
        MAX_FORM_MEMORY_SIZE=256 * 1024, MAX_FORM_PARTS=100,
        TRUSTED_HOSTS=['127.0.0.1', 'localhost'], SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE='Strict', SESSION_IDLE_SECONDS=15 * 60, DEMO_PASSWORD=None,
    )
    for name, default in DEFAULTS.items():
        value = private.get(name) or default
        app.config[name] = int(value) if isinstance(default, int) else value
    if config:
        app.config.update(config)
    if app.config['OTP_LENGTH'] != 6:
        raise ValueError('OTP_LENGTH debe tener el valor 6.')
    Path(app.instance_path).mkdir(parents=True, exist_ok=True)
    db.init_app(app)

    from . import admin, auth, cases, hiring, main
    from .commands import register_commands

    login.login_view = 'auth.sign_in'
    login.login_message = 'Inicia sesión para continuar.'
    login.init_app(app)
    csrf.init_app(app)
    app.before_request(auth.check_session)
    for module in (auth, main, cases, hiring, admin):
        app.register_blueprint(module.bp)
    register_commands(app)

    @app.template_filter('localdate')
    def localdate(timestamp, pattern='%d/%m/%Y %H:%M'):
        return datetime.fromtimestamp(timestamp, LIMA).strftime(pattern)

    @app.after_request
    def headers(response):
        response.headers['X-Content-Type-Options'] = 'nosniff'
        response.headers['Referrer-Policy'] = 'no-referrer'
        response.headers['Content-Security-Policy'] = (
            "default-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
        )
        if request.endpoint != 'static':
            response.headers['Cache-Control'] = 'no-store'
        return response

    @app.context_processor
    def session_context():
        return {'session_deadline': getattr(g, 'deadline', None),
                'session_warning': app.config['SESSION_WARNING_SECONDS']}

    @app.errorhandler(SecurityError)
    def untrusted_host(_):
        return 'Acceso disponible únicamente desde la interfaz local.', 400, {'Content-Type': 'text/plain; charset=utf-8'}

    @app.errorhandler(400)
    @app.errorhandler(403)
    @app.errorhandler(404)
    @app.errorhandler(409)
    @app.errorhandler(413)
    @app.errorhandler(429)
    def user_error(error):
        messages = {400: 'Revisa los datos o recarga la página antes de continuar.',
                    403: 'Tu cuenta no tiene acceso a este recurso.',
                    404: 'No encontramos el recurso solicitado.',
                    409: 'El registro cambió. Vuelve a abrirlo para continuar.',
                    413: 'El archivo supera el tamaño permitido.',
                    429: 'Has realizado demasiadas solicitudes. Inténtalo más tarde.'}
        return render_template('error.html', message=messages[error.code], code=error.code), error.code

    return app
