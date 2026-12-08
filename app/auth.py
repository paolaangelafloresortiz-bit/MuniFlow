import hmac
import re
import secrets

from flask import Blueprint, abort, current_app, flash, g, jsonify, redirect, render_template, request, session, url_for
from flask_login import current_user, login_required, login_user, logout_user
from sqlalchemy import delete, func, or_, select
from sqlalchemy.exc import IntegrityError
from werkzeug.security import check_password_hash, generate_password_hash

from . import login
from .forms import LoginForm, PasswordForm, ProfileForm, RegistrationForm
from .mail import code_validity, send_code
from .models import Challenge, LoginSession, RateEvent, User, db, now, write_lock

bp = Blueprint('auth', __name__)
DUMMY_HASH = generate_password_hash(secrets.token_urlsafe(32))


@login.user_loader
def load_user(identifier):
    record = getattr(g, 'login_record', None)
    if record and str(record.user_id) == identifier:
        return db.session.get(User, record.user_id)
    return None


def check_session():
    endpoint = request.endpoint or ''
    if endpoint in ('static', 'main.health'):
        return
    token = session.get('login_token')
    if not token:
        return
    stamp = now()
    idle_seconds = current_app.config['SESSION_IDLE_SECONDS']
    record = db.session.get(LoginSession, token)
    user = db.session.get(User, record.user_id) if record else None
    if not user or not user.active or stamp >= record.touched + idle_seconds:
        if record:
            db.session.delete(record)
            db.session.commit()
        session.clear()
        if user and user.active and endpoint not in ('main.notice_count', 'auth.activity'):
            flash('Tu sesión caducó por inactividad. Vuelve a iniciar sesión.', 'error')
        return
    passive = endpoint in {'main.notice_count', 'main.document', 'auth.photo', 'admin.chart'}
    page = request.headers.get('Sec-Fetch-Dest', 'document') == 'document'
    if endpoint == 'auth.activity' or (page and not passive):
        if stamp > record.touched:
            record.touched = stamp
            db.session.commit()
            session.modified = True
    g.deadline = record.touched + idle_seconds
    g.login_record = record


def keyed(value):
    key = current_app.secret_key
    return hmac.digest(key.encode() if isinstance(key, str) else key, value.encode(), 'sha256').hex()


def origin():
    return keyed(f'origin/{request.remote_addr or "local"}')


def permit_rate(kind, identity, account_max, origin_max):
    stamp = now()
    window = 900
    db.session.execute(delete(RateEvent).where(RateEvent.created <= stamp - window))
    buckets = []
    for scope, value, maximum in (('account', identity, account_max), ('origin', origin(), origin_max)):
        bucket = keyed(f'{kind}/{scope}/{value}')
        count = db.session.scalar(select(func.count()).select_from(RateEvent).where(RateEvent.bucket == bucket))
        if count >= maximum:
            return False
        buckets.append(bucket)
    db.session.add_all(RateEvent(bucket=bucket, created=stamp) for bucket in buckets)
    return True


def duplicate(form, user_id=None):
    fields = [name for name in ('username', 'email', 'dni') if hasattr(form, name)]
    matches = db.session.scalars(select(User).where(
        User.id != user_id, or_(*(getattr(User, name) == getattr(form, name).data for name in fields))
    ))
    found = False
    for match in matches:
        for name in fields:
            field = getattr(form, name)
            if field.data == getattr(match, name):
                field.errors.append('Este valor ya está registrado.')
                found = True
    return found


def revoke(user_id):
    for model in (LoginSession, Challenge):
        db.session.execute(delete(model).where(model.user_id == user_id))


def deliver(challenge, user):
    while True:
        code = f'{secrets.randbelow(1_000_000):06d}'
        digest = keyed(f'otp/{challenge.token}/{code}')
        if challenge.digest is None or not hmac.compare_digest(challenge.digest, digest):
            break
    challenge.digest = None
    challenge.sent = now()
    if send_code(user.email, code):
        challenge.digest = digest
        return True
    return False


def request_delivery(challenge, user, stamp, *, retry):
    config = current_app.config
    if retry and stamp < challenge.sent + config['OTP_RESEND_SECONDS']:
        return f"Espera {config['OTP_RESEND_SECONDS']} segundos entre envíos.", 'error'
    if retry and challenge.resends >= config['OTP_MAX_RESENDS']:
        return 'Alcanzaste el límite de reenvíos.', 'error'
    if not permit_rate('delivery', user.email, 5, 32):
        return 'Demasiadas solicitudes. Inténtalo más tarde.', 'error'
    if retry:
        challenge.resends += 1
    if deliver(challenge, user):
        return ('Enviamos un nuevo código.' if retry else None), 'success'
    if retry:
        return 'No pudimos enviar el código. Inténtalo más tarde.', 'error'
    return 'No pudimos enviar el código. Puedes volver a solicitarlo desde la verificación.', 'error'


@bp.route('/acceso', methods=['GET', 'POST'])
def sign_in():
    if current_user.is_authenticated:
        return redirect(url_for('main.dashboard'))
    form = LoginForm()
    if form.validate_on_submit():
        write_lock()
        allowed = permit_rate('login', form.email.data, 8, 48)
        user = db.session.scalar(select(User).where(User.email == form.email.data)) if allowed else None
        password_ok = allowed and check_password_hash(user.password_hash if user else DUMMY_HASH, form.password.data)
        outcome = 'El correo o la contraseña no son válidos.'
        if not allowed:
            outcome = 'Demasiadas solicitudes. Inténtalo más tarde.'
        if user and user.active and password_ok:
            stamp = now()
            challenge = db.session.scalar(select(Challenge).where(Challenge.user_id == user.id))
            config = current_app.config
            if challenge and ((challenge.locked_until and stamp >= challenge.locked_until) or
                              stamp >= max(challenge.started + config['OTP_FLOW_SECONDS'], challenge.locked_until)):
                db.session.delete(challenge)
                db.session.flush()
                challenge = None
            if challenge and stamp < challenge.locked_until:
                outcome = 'El acceso está bloqueado temporalmente. Inténtalo más tarde.'
            elif challenge and not hmac.compare_digest(challenge.origin, origin()):
                outcome = 'Ya hay una verificación pendiente para esta cuenta. Inténtalo más tarde.'
            else:
                feedback = None
                if not challenge:
                    challenge = Challenge(token=secrets.token_hex(32), user_id=user.id, origin=origin(), started=stamp)
                    db.session.add(challenge)
                    db.session.flush()
                    feedback, category = request_delivery(challenge, user, stamp, retry=False)
                elif not challenge.digest or stamp >= challenge.sent + config['OTP_EXPIRATION_SECONDS']:
                    feedback, category = request_delivery(challenge, user, stamp, retry=True)
                session['challenge'] = challenge.token
                db.session.commit()
                if feedback:
                    flash(feedback, category)
                return redirect(url_for('auth.verify'))
        db.session.commit()
        flash(outcome, 'error')
    return render_template('access.html', heading='Iniciar sesión', form=form, mode='login')


@bp.route('/registro', methods=['GET', 'POST'])
def register():
    if current_user.is_authenticated:
        return redirect(url_for('main.dashboard'))
    form = RegistrationForm()
    if form.validate_on_submit():
        write_lock()
        if not duplicate(form):
            user = User(password_hash=generate_password_hash(form.password.data))
            for field in ('names', 'surnames', 'dni', 'phone', 'email', 'username'):
                setattr(user, field, getattr(form, field).data)
            db.session.add(user)
            db.session.commit()
            flash('Tu cuenta está lista. Inicia sesión para verificar tu correo.', 'success')
            return redirect(url_for('auth.sign_in'))
    return render_template('access.html', heading='Registro ciudadano', form=form, mode='register')


@bp.route('/verificar', methods=['GET', 'POST'])
def verify():
    if current_user.is_authenticated:
        return redirect(url_for('main.dashboard'))
    if request.method == 'POST':
        write_lock()
    challenge = db.session.get(Challenge, session.get('challenge', ''))
    user = db.session.get(User, challenge.user_id) if challenge else None
    stamp = now()
    config = current_app.config
    if (not user or not user.active or challenge.origin != origin() or
            stamp >= challenge.started + config['OTP_FLOW_SECONDS']):
        session.pop('challenge', None)
        flash('Inicia sesión para solicitar un nuevo código.', 'error')
        return redirect(url_for('auth.sign_in'))
    locked = stamp < challenge.locked_until
    if request.method == 'POST':
        if locked or challenge.attempts >= config['OTP_MAX_ATTEMPTS']:
            flash('Demasiados intentos. Espera a que termine el bloqueo.', 'error')
        elif request.form.get('action') == 'resend':
            feedback, category = request_delivery(challenge, user, stamp, retry=True)
            flash(feedback, category)
        elif request.form.get('action') == 'verify':
            code = request.form.get('code', '')
            if not challenge.digest or stamp >= challenge.sent + config['OTP_EXPIRATION_SECONDS']:
                flash('El código no está vigente. Solicita uno nuevo.', 'error')
            elif re.fullmatch(r'[0-9]{6}', code) and hmac.compare_digest(
                challenge.digest, keyed(f'otp/{challenge.token}/{code}')
            ):
                token = secrets.token_hex(32)
                db.session.delete(challenge)
                db.session.add(LoginSession(token=token, user_id=user.id, created=stamp, touched=stamp))
                db.session.commit()
                session.clear()
                session['login_token'] = token
                login_user(user)
                return redirect(url_for('main.dashboard'))
            else:
                challenge.attempts += 1
                if challenge.attempts >= config['OTP_MAX_ATTEMPTS']:
                    challenge.locked_until = stamp + config['OTP_LOCKOUT_SECONDS']
                    challenge.digest = None
                flash('Código incorrecto.' if challenge.digest else 'Demasiados intentos. Verificación bloqueada.', 'error')
        else:
            abort(400)
        db.session.commit()
        return redirect(url_for('auth.verify'))
    return render_template('access.html', heading='Verifica tu acceso', mode='otp', locked=locked,
                           validity=code_validity(),
                           wait=max(0, challenge.sent + config['OTP_RESEND_SECONDS'] - stamp),
                           can_resend=challenge.resends < config['OTP_MAX_RESENDS'] and
                           challenge.attempts < config['OTP_MAX_ATTEMPTS'])


@bp.post('/salir')
@login_required
def sign_out():
    db.session.delete(g.login_record)
    db.session.commit()
    logout_user()
    session.clear()
    return redirect(url_for('auth.sign_in'))


@bp.post('/sesion/actividad')
def activity():
    if not current_user.is_authenticated:
        return jsonify(active=False), 401
    return jsonify(active=True, deadline=g.deadline, now=now())


@bp.route('/perfil', methods=['GET', 'POST'])
@login_required
def profile():
    from .documents import discard, save_photo

    form = ProfileForm(obj=current_user)
    password = PasswordForm(prefix='password')
    if request.method == 'POST':
        if request.form.get('action') == 'password' and password.validate():
            if not check_password_hash(current_user.password_hash, password.current.data):
                password.current.errors.append('La contraseña actual no coincide.')
            else:
                current_user.password_hash = generate_password_hash(password.password.data)
                revoke(current_user.id)
                db.session.commit()
                logout_user()
                session.clear()
                flash('Contraseña cambiada. Vuelve a iniciar sesión.', 'success')
                return redirect(url_for('auth.sign_in'))
        elif request.form.get('action') == 'profile' and form.validate() and not duplicate(form, current_user.id):
            previous = current_user.photo
            uploaded = request.files.get('photo')
            new_photo = None
            try:
                if uploaded and uploaded.filename:
                    new_photo = save_photo(uploaded)
                    current_user.photo = new_photo
                form.populate_obj(current_user)
                db.session.commit()
            except (ValueError, IntegrityError) as error:
                db.session.rollback()
                discard(new_photo)
                flash(str(error) if isinstance(error, ValueError) else 'El nombre de usuario ya existe.', 'error')
            else:
                if new_photo:
                    discard(previous)
                flash('Perfil actualizado.', 'success')
                return redirect(url_for('auth.profile'))
    return render_template('profile.html', form=form, password=password)


@bp.get('/perfil/foto')
@login_required
def photo():
    from .documents import serve

    return serve(current_user.photo, 'perfil.jpg', 'image/jpeg', attachment=False)
