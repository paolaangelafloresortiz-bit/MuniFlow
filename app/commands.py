import io
import json

import click
from email_validator import EmailNotValidError, validate_email
from flask import current_app
from reportlab.pdfgen import canvas
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from werkzeug.security import generate_password_hash

from . import ROOT
from .auth import duplicate, revoke
from .cases import new_case
from .documents import analyze, discard, store
from .forms import RegistrationForm
from .models import (Application, Area, Audit, Case, COMPLEXITIES, Document, Service, STATES,
                     User, Vacancy, db, now, write_lock)
from .workflows import assess, assess_open, check_deadlines

DEMO_MARKER = 'Datos ficticios inicializados'


def initialize():
    db.create_all()
    write_lock()
    catalog = json.loads((ROOT / 'datasets' / 'catalogo_servicios.json').read_text(encoding='utf-8-sig'))
    for row in catalog:
        name = row['departamento']
        area = db.session.scalar(select(Area).where(Area.model_name == name))
        if not area:
            area = db.session.scalar(select(Area).where(Area.name == name))
            if not area:
                area = Area(name=name, model_name=name)
                db.session.add(area)
            else:
                area.model_name = name
        service = db.session.scalar(select(Service).where(Service.model_name == row['servicio']))
        if not service:
            service = db.session.scalar(select(Service).where(Service.name == row['servicio']))
            if not service:
                db.session.add(Service(name=row['servicio'], model_name=row['servicio'], area=area,
                                       days=row['plazo'], requirements=row['requisitos']))
            else:
                service.model_name = row['servicio']
    db.session.commit()


def demo_pdf(index):
    output = io.BytesIO()
    pdf = canvas.Canvas(output)
    lines = (
        f'Currículo ficticio {index}',
        'Formación académica en ingeniería de software y administración.',
        'Experiencia laboral como asistente administrativo durante tres años.',
        'Manejo de Python, SQL y herramientas de análisis de datos.',
        'Curso de gestión de archivos y certificación en hojas de cálculo.',
        'Disponible para horario de oficina y trabajo presencial.',
    )
    for position, line in enumerate(lines):
        pdf.drawString(55, 780 - position * 26, line)
    pdf.save()
    return output.getvalue()


def seed(password):
    write_lock()
    if db.session.scalar(select(Audit.id).where(Audit.action == DEMO_MARKER).limit(1)):
        return False
    service_rows = db.session.scalars(select(Service).where(Service.model_name.is_not(None)).order_by(Service.id)).all()
    if len(service_rows) < 8:
        raise click.ClickException('Inicializa primero el catálogo con init-db.')
    paths = []
    try:
        password_hash = generate_password_hash(password)
        staff = [User(names=f'Persona {chr(65 + i)}', surnames='Ejemplo Municipal', dni=f'00001{i:03d}',
                      email=f'trabajador{i + 1}@example.test', username=f'trabajador{i + 1}',
                      role='trabajador', password_hash=password_hash, area=service.area, demo=True)
                 for i, service in enumerate(service_rows[:8])]
        citizens = [User(names=f'Persona {chr(65 + i)}', surnames='Prueba Vecinal', dni=f'00002{i:03d}',
                         email=f'ciudadano{i + 1}@example.test', username=f'ciudadano{i + 1}',
                         password_hash=password_hash, demo=True) for i in range(4)]
        db.session.add_all(staff + citizens)
        db.session.flush()
        stamp = now()
        closed = []
        for index in range(30):
            state = STATES[index % len(STATES)]
            service = service_rows[index % len(service_rows)]
            citizen = citizens[index % len(citizens)]
            elapsed = (index * 3) % 48
            case = new_case(service, citizen.id, f'Solicitud ficticia · {service.name} ({index + 1})',
                            'Expediente con datos sintéticos para la presentación académica.',
                            created=stamp - elapsed * 86400, state=state)
            case.complexity = COMPLEXITIES[(index // 3) % 3]
            case.observations = (index // 2) % 5
            db.session.add(Audit(case_id=case.id, actor_id=citizen.id, action='Expediente ficticio registrado'))
            if state != 'Registrado':
                db.session.add(Audit(case_id=case.id, action=f'Estado: {state}'))
            if state in STATES[-2:]:
                closed.append(case)
            count = min(case.requirements, (index * 3) % 8)
            if count:
                payload = demo_pdf(index + 1)
                for number in range(1, count + 1):
                    key = store(payload, 'pdf')
                    paths.append(key)
                    db.session.add(Document(case_id=case.id, requirement=number, key=key,
                                            name=f'Requisito-{number:02}.pdf'))
        assess_open()
        for case in closed:
            assess(case)
        for index, title in enumerate(('Apoyo en gestión documental', 'Asistencia en servicios municipales')):
            vacancy = Vacancy(title=title, description='Convocatoria ficticia para una demostración académica.',
                              deadline=stamp + (14 + index * 7) * 86400, state='Publicada',
                              requirements=['Constancia de estudios', 'Experiencia documental acreditada'],
                              reviewer=staff[index])
            for citizen in citizens[index:index + 2]:
                application = Application(citizen_id=citizen.id, vacancy=vacancy, requirements=vacancy.requirements)
                db.session.add(application)
                db.session.flush()
                key = store(demo_pdf(application.id), 'pdf')
                paths.append(key)
                document = Document(application_id=application.id, key=key, name='Curriculo-ficticio.pdf')
                analyze(document)
                db.session.add_all((document, Audit(application_id=application.id, actor_id=citizen.id,
                                                    action='Postulación ficticia presentada')))
        db.session.add(Audit(action=DEMO_MARKER, internal=True))
        db.session.commit()
    except Exception:
        db.session.rollback()
        for key in paths:
            discard(key)
        raise
    return True


def register_commands(app):
    @app.cli.command('init-db')
    def init_db():
        initialize()
        click.echo('SQLite y catálogo inicializados.')

    @app.cli.command('create-admin')
    def create_admin():
        fields = {}
        for name, label in (('names', 'Nombres'), ('surnames', 'Apellidos'), ('dni', 'DNI'),
                            ('email', 'Correo'), ('username', 'Nombre de usuario')):
            fields[name] = click.prompt(label)
        fields['password'] = click.prompt('Contraseña', hide_input=True, confirmation_prompt=True)
        with app.test_request_context():
            form = RegistrationForm(data=fields, meta={'csrf': False})
            if not form.validate():
                raise click.ClickException(' '.join(f'{name}: {", ".join(errors)}' for name, errors in form.errors.items()))
            write_lock()
            if duplicate(form):
                raise click.ClickException('El correo, DNI o nombre de usuario ya está registrado.')
            user = User(role='administrador', password_hash=generate_password_hash(form.password.data))
            for name in ('names', 'surnames', 'dni', 'email', 'username'):
                setattr(user, name, getattr(form, name).data)
            db.session.add(user)
            db.session.flush()
            db.session.add(Audit(action=f'Cuenta administradora {user.id} creada por consola'))
            db.session.commit()
        click.echo('Cuenta administradora creada.')

    @app.cli.command('seed-demo')
    def seed_demo():
        if db.session.scalar(select(Audit.id).where(Audit.action == DEMO_MARKER).limit(1)):
            click.echo('Los datos ficticios ya existen.')
            return
        password = current_app.config['DEMO_PASSWORD'] or click.prompt(
            'Contraseña común para las cuentas ficticias', hide_input=True, confirmation_prompt=True)
        if not 12 <= len(password) <= 128:
            raise click.ClickException('La contraseña debe tener entre 12 y 128 caracteres.')
        try:
            created = seed(password)
        except IntegrityError:
            raise click.ClickException('Los identificadores de demostración coinciden con cuentas existentes.') from None
        if created:
            click.echo('Se crearon 30 expedientes, ocho trabajadores, cuatro ciudadanos, dos convocatorias y cuatro postulaciones.')
        else:
            click.echo('Los datos ficticios ya existen.')

    @app.cli.command('reevaluate-cases')
    def reevaluate_cases():
        write_lock()
        assess_open()
        db.session.commit()
        check_deadlines()
        click.echo('Reevaluación de expedientes activos completada.')

    @app.cli.command('change-demo-email')
    @click.argument('username')
    @click.argument('email')
    def change_demo_email(username, email):
        try:
            email = validate_email(email.strip(), check_deliverability=False).normalized.casefold()
        except EmailNotValidError:
            raise click.ClickException('Indica una dirección autorizada con formato válido.') from None
        write_lock()
        user = db.session.scalar(select(User).where(User.username == username.casefold(), User.demo.is_(True)))
        if not user:
            raise click.ClickException('No existe una cuenta ficticia con ese nombre de usuario.')
        if db.session.scalar(select(User.id).where(User.email == email, User.id != user.id)):
            raise click.ClickException('La dirección ya está registrada.')
        user.email = email
        revoke(user.id)
        db.session.add(Audit(action=f'Correo de la cuenta ficticia {user.id} actualizado por consola'))
        db.session.commit()
        click.echo('Correo ficticio actualizado. Las sesiones anteriores se revocaron.')
