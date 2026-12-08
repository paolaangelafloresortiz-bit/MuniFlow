import time

from flask_login import UserMixin
from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import event
from sqlalchemy.engine import Engine

db = SQLAlchemy()

OPEN_STATES = ('Registrado', 'En revisión', 'Observado', 'En proceso')
CLOSED_STATES = ('Resuelto', 'Rechazado')
STATES = OPEN_STATES + CLOSED_STATES
COMPLEXITIES = ('Simple', 'Moderada', 'Compleja')
DOCUMENT_STATES = ('Pendiente', 'Validado', 'Observado')
APPLICATION_STATES = ('Presentada', 'En revisión', 'Observada', 'Subsanada', 'Revisión finalizada')


def now():
    return int(time.time())


@event.listens_for(Engine, 'connect')
def sqlite_constraints(connection, _):
    import sqlite3

    if isinstance(connection, sqlite3.Connection):
        connection.execute('PRAGMA foreign_keys = ON')
        connection.execute('PRAGMA busy_timeout = 20000')


def write_lock():
    # Serializa las transiciones y la verificación de códigos en SQLite.
    db.session.connection().exec_driver_sql('BEGIN IMMEDIATE')


class Area(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(120), unique=True, nullable=False)
    model_name = db.Column(db.String(120))
    active = db.Column(db.Boolean, nullable=False, default=True)


class User(UserMixin, db.Model):
    id = db.Column(db.Integer, primary_key=True)
    names = db.Column(db.String(60), nullable=False)
    surnames = db.Column(db.String(80), nullable=False)
    dni = db.Column(db.String(8), unique=True, nullable=False)
    phone = db.Column(db.String(9))
    email = db.Column(db.String(254), unique=True, nullable=False)
    username = db.Column(db.String(30), unique=True, nullable=False)
    password_hash = db.Column(db.String(256), nullable=False)
    role = db.Column(db.String(20), nullable=False, default='ciudadano')
    active = db.Column(db.Boolean, nullable=False, default=True)
    area_id = db.Column(db.ForeignKey('area.id'), index=True)
    area = db.relationship(Area)
    photo = db.Column(db.String(64))
    demo = db.Column(db.Boolean, nullable=False, default=False)

    @property
    def is_active(self):
        return self.active

    @property
    def full_name(self):
        return f'{self.names} {self.surnames}'


class LoginSession(db.Model):
    token = db.Column(db.String(64), primary_key=True)
    user_id = db.Column(db.ForeignKey('user.id'), nullable=False, index=True)
    created = db.Column(db.Integer, nullable=False, default=now)
    touched = db.Column(db.Integer, nullable=False, default=now)


class Challenge(db.Model):
    token = db.Column(db.String(64), primary_key=True)
    user_id = db.Column(db.ForeignKey('user.id'), nullable=False, unique=True)
    origin = db.Column(db.String(64), nullable=False)
    digest = db.Column(db.String(64))
    started = db.Column(db.Integer, nullable=False)
    sent = db.Column(db.Integer, nullable=False, default=0)
    attempts = db.Column(db.Integer, nullable=False, default=0)
    resends = db.Column(db.Integer, nullable=False, default=0)
    locked_until = db.Column(db.Integer, nullable=False, default=0)


class RateEvent(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    bucket = db.Column(db.String(64), nullable=False, index=True)
    created = db.Column(db.Integer, nullable=False, index=True)


class Service(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(150), unique=True, nullable=False)
    model_name = db.Column(db.String(150))
    area_id = db.Column(db.ForeignKey('area.id'), nullable=False)
    area = db.relationship(Area)
    days = db.Column(db.Integer, nullable=False)
    requirements = db.Column(db.Integer, nullable=False)
    active = db.Column(db.Boolean, nullable=False, default=True)


class Case(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    code = db.Column(db.String(24), unique=True, nullable=False)
    citizen_id = db.Column(db.ForeignKey('user.id'), nullable=False, index=True)
    citizen = db.relationship(User)
    service_id = db.Column(db.ForeignKey('service.id'), nullable=False)
    service = db.relationship(Service)
    area_id = db.Column(db.ForeignKey('area.id'), nullable=False, index=True)
    area = db.relationship(Area)
    model_service = db.Column(db.String(150), nullable=False)
    model_area = db.Column(db.String(120), nullable=False)
    subject = db.Column(db.String(150), nullable=False)
    description = db.Column(db.Text, nullable=False)
    created = db.Column(db.Integer, nullable=False, default=now)
    due = db.Column(db.Integer, nullable=False)
    days = db.Column(db.Integer, nullable=False)
    requirements = db.Column(db.Integer, nullable=False)
    complexity = db.Column(db.String(20), nullable=False, default='Moderada')
    observations = db.Column(db.Integer, nullable=False, default=0)
    state = db.Column(db.String(20), nullable=False, default='Registrado')
    rejection = db.Column(db.String(1000))
    risk = db.Column(db.String(12), nullable=False, default='Pendiente')
    overdue_notice = db.Column(db.Boolean, nullable=False, default=False)


class RiskAssessment(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    case_id = db.Column(db.ForeignKey('case.id'), nullable=False, index=True)
    created = db.Column(db.Integer, nullable=False, default=now)
    inputs = db.Column(db.JSON, nullable=False)
    probability = db.Column(db.Float)
    result = db.Column(db.String(12), nullable=False)


class CaseRequirement(db.Model):
    case_id = db.Column(db.ForeignKey('case.id'), primary_key=True)
    number = db.Column(db.Integer, primary_key=True)
    state = db.Column(db.String(12), nullable=False, default='Pendiente')
    note = db.Column(db.String(1000))


class Vacancy(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    title = db.Column(db.String(150), nullable=False)
    description = db.Column(db.Text, nullable=False)
    deadline = db.Column(db.Integer, nullable=False)
    state = db.Column(db.String(12), nullable=False, default='Borrador')
    requirements = db.Column(db.JSON, nullable=False)
    reviewer_id = db.Column(db.ForeignKey('user.id'))
    reviewer = db.relationship(User)


class Application(db.Model):
    __table_args__ = (db.UniqueConstraint('citizen_id', 'vacancy_id'),)
    id = db.Column(db.Integer, primary_key=True)
    citizen_id = db.Column(db.ForeignKey('user.id'), nullable=False, index=True)
    citizen = db.relationship(User)
    vacancy_id = db.Column(db.ForeignKey('vacancy.id'), nullable=False)
    vacancy = db.relationship(Vacancy)
    created = db.Column(db.Integer, nullable=False, default=now)
    state = db.Column(db.String(24), nullable=False, default='Presentada')
    requirements = db.Column(db.JSON, nullable=False)
    checks = db.Column(db.JSON, nullable=False, default=dict)


class Document(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    case_id = db.Column(db.ForeignKey('case.id'), index=True)
    application_id = db.Column(db.ForeignKey('application.id'), index=True)
    requirement = db.Column(db.Integer)
    name = db.Column(db.String(200), nullable=False)
    key = db.Column(db.String(64), unique=True, nullable=False)
    created = db.Column(db.Integer, nullable=False, default=now)
    analysis = db.Column(db.String(40))
    fragments = db.Column(db.JSON)
    state = db.Column(db.String(12), nullable=False, default='Pendiente')
    note = db.Column(db.String(1000))


class Audit(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    actor_id = db.Column(db.ForeignKey('user.id'))
    actor = db.relationship(User)
    case_id = db.Column(db.ForeignKey('case.id'), index=True)
    application_id = db.Column(db.ForeignKey('application.id'), index=True)
    action = db.Column(db.String(200), nullable=False)
    note = db.Column(db.String(1000))
    internal = db.Column(db.Boolean, nullable=False, default=False)
    created = db.Column(db.Integer, nullable=False, default=now)


class Notice(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.ForeignKey('user.id'), nullable=False, index=True)
    message = db.Column(db.String(200), nullable=False)
    case_id = db.Column(db.ForeignKey('case.id'))
    application_id = db.Column(db.ForeignKey('application.id'))
    read = db.Column(db.Boolean, nullable=False, default=False)
    created = db.Column(db.Integer, nullable=False, default=now)


class Rating(db.Model):
    case_id = db.Column(db.ForeignKey('case.id'), primary_key=True)
    score = db.Column(db.Integer, nullable=False)
    comment = db.Column(db.String(500))
    created = db.Column(db.Integer, nullable=False, default=now)
