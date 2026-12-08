import csv
import io
import json
from datetime import datetime
from xml.sax.saxutils import escape

from flask import Blueprint, abort, flash, redirect, render_template, request, send_file, url_for
from flask_login import current_user
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle
from reportlab.platypus import Paragraph, SimpleDocTemplate, Table, TableStyle
from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from werkzeug.security import generate_password_hash

from . import LIMA, ROOT
from .auth import duplicate, revoke
from .cases import filter_options, filtered_cases
from .forms import IdentityForm
from .ml import LOW_CONFIDENCE, VARIABLES, classify, metadata, model_warning, risk
from .models import Area, Audit, Case, COMPLEXITIES, OPEN_STATES, Rating, Service, User, Vacancy, db, now, write_lock
from .workflows import integer, note, roles, value

bp = Blueprint('admin', __name__, url_prefix='/administracion')
ADMIN = roles('administrador')
MODELS = {'areas': Area, 'servicios': Service, 'usuarios': User}
ROLE_NAMES = ('administrador', 'trabajador', 'ciudadano')
CHARTS = ('distribucion_riesgo.png', 'matriz_riesgo.png', 'curva_roc.png', 'matriz_curriculos.png')
SAMPLES = (
    'Ingeniería de Software en un instituto tecnológico.',
    'Tres años de experiencia como asistente administrativo.',
    'Manejo de Python, SQL y hojas de cálculo.',
    'Certificación en gestión documental y archivo digital.',
    'Disponibilidad para horario de oficina.',
)


def model_for(section):
    if section not in MODELS:
        abort(404)
    return MODELS[section]


@bp.get('/catalogo/<section>')
@ADMIN
def catalog(section):
    model = model_for(section)
    search = request.args.get('q', '').strip()[:150]
    query = select(model)
    if model == User:
        query = query.order_by(User.surnames, User.names)
        if search:
            query = query.where(or_(*(field.icontains(search, autoescape=True)
                                     for field in (User.names, User.surnames, User.email, User.username, User.dni))))
    else:
        query = query.order_by(model.name)
        if search:
            query = query.where(model.name.icontains(search, autoescape=True))
    return render_template('catalog.html', rows=db.session.scalars(query).all(), section=section)


@bp.route('/catalogo/<section>/nuevo', defaults={'record_id': None}, methods=['GET', 'POST'])
@bp.route('/catalogo/<section>/<int:record_id>', methods=['GET', 'POST'])
@ADMIN
def edit(section, record_id):
    model = model_for(section)
    if request.method == 'POST':
        write_lock()
    record = db.get_or_404(model, record_id) if record_id else None
    form = IdentityForm(obj=record) if model == User else None
    if request.method == 'POST' and (form is None or form.validate()):
        item = record or model()
        try:
            if model == User:
                edit_user(item, form)
            else:
                edit_catalog(item)
            db.session.add(item)
            db.session.flush()
            note(f'{section.capitalize()} · Registro {item.id} {"editado" if record else "creado"}')
            db.session.commit()
        except (ValueError, IntegrityError) as error:
            db.session.rollback()
            flash(str(error) if isinstance(error, ValueError) else 'Ya existe un registro con esos datos.', 'error')
        else:
            flash('Registro guardado.', 'success')
            return redirect(url_for('admin.catalog', section=section))
    areas = db.session.scalars(select(Area).where(Area.active).order_by(Area.name)).all()
    return render_template('catalog_edit.html', section=section, record=record, form=form,
                           areas=areas, roles=ROLE_NAMES)


def edit_user(item, form):
    if duplicate(form, item.id):
        raise ValueError('Corrige los datos duplicados.')
    role = request.form.get('role')
    if role not in ROLE_NAMES:
        raise ValueError('Selecciona un rol válido.')
    area = db.session.get(Area, request.form.get('area', type=int)) if role == 'trabajador' else None
    if role == 'trabajador' and (not area or not area.active):
        raise ValueError('Asigna un área activa al trabajador.')
    if item.id == current_user.id and (role != item.role or form.email.data != item.email):
        raise ValueError('Otra cuenta administradora debe realizar ese cambio.')
    if item.id and item.role == 'trabajador' and role != item.role:
        guard_reviewer(item.id)
    password = request.form.get('password', '')
    if (password or not item.id) and not 12 <= len(password) <= 128:
        raise ValueError('La contraseña debe tener entre 12 y 128 caracteres.')
    if item.id and (item.email != form.email.data or item.role != role or item.area_id != (area.id if area else None) or password):
        revoke(item.id)
    for column in ('names', 'surnames', 'dni', 'phone', 'email', 'username'):
        setattr(item, column, getattr(form, column).data)
    item.role, item.area = role, area
    if password:
        item.password_hash = generate_password_hash(password)


def guard_reviewer(user_id):
    assignment = db.session.scalar(select(Vacancy.id).where(
        Vacancy.reviewer_id == user_id, Vacancy.state.in_(('Borrador', 'Publicada'))).limit(1))
    if assignment:
        raise ValueError('Reasigna primero las convocatorias activas de este trabajador.')


def edit_catalog(item):
    item.name = value('nombre', 150 if isinstance(item, Service) else 120)
    if isinstance(item, Service):
        area = db.session.get(Area, request.form.get('area', type=int))
        if not area or not area.active:
            raise ValueError('Selecciona un área activa.')
        item.area = area
        item.days = integer('plazo', 1, 365)
        item.requirements = integer('requisitos', 0, 30)


@bp.post('/catalogo/<section>/<int:record_id>/estado')
@ADMIN
def toggle(section, record_id):
    write_lock()
    record = db.get_or_404(model_for(section), record_id)
    try:
        if isinstance(record, User):
            if record.id == current_user.id:
                raise ValueError('Otra cuenta administradora debe realizar ese cambio.')
            if record.role == 'trabajador':
                if record.active:
                    guard_reviewer(record.id)
                elif not record.area or not record.area.active:
                    raise ValueError('Asigna primero un área activa.')
            revoke(record.id)
        elif isinstance(record, Area) and record.active:
            for model, condition in (
                (User, (User.role == 'trabajador') & User.active),
                (Case, Case.state.in_(OPEN_STATES)),
                (Service, Service.active),
            ):
                if db.session.scalar(select(model.id).where(model.area_id == record.id, condition).limit(1)):
                    raise ValueError('Reasigna los trabajadores, cierra los expedientes y desactiva los servicios vinculados.')
        elif isinstance(record, Service) and not record.active and not record.area.active:
            raise ValueError('El área del servicio debe estar activa.')
        record.active = not record.active
        note(f'{section.capitalize()} · Registro {record.id} {"activado" if record.active else "desactivado"}')
        db.session.commit()
    except ValueError as error:
        db.session.rollback()
        flash(str(error), 'error')
    return redirect(url_for('admin.catalog', section=section))


@bp.get('/reportes')
@ADMIN
def reports():
    rows = db.session.scalars(filtered_cases()).all()
    opened = [row for row in rows if row.state in OPEN_STATES]
    distributions = {label: sum(row.risk == label for row in rows) for label in ('Bajo', 'Moderado', 'Alto', 'Pendiente')}
    scores = db.session.execute(select(Rating, Case).join(Case).where(
        Rating.case_id.in_(filtered_cases().with_only_columns(Case.id).order_by(None))
    ).order_by(Rating.created.desc())).all()
    average = sum(rating.score for rating, _ in scores) / len(scores) if scores else None
    return render_template('reports.html', rows=rows, opened=len(opened), closed=len(rows) - len(opened),
                           overdue=sum(row.due < now() for row in opened), distributions=distributions,
                           scores=scores, average=average, rating_dist={score: sum(r.score == score for r, _ in scores)
                                                                       for score in range(1, 6)}, **filter_options())


def csv_cell(value):
    text = str(value)
    if text.lstrip().startswith(('=', '+', '-', '@')) or text.startswith(('\t', '\r', '\n')):
        return "'" + text
    return text


@bp.get('/reportes/<fmt>')
@ADMIN
def export(fmt):
    if fmt not in ('csv', 'pdf'):
        abort(404)
    headers = ('Código', 'Asunto', 'Servicio', 'Área', 'Registro', 'Estado', 'Riesgo')
    rows = [(row.code, row.subject, row.service.name, row.area.name,
             datetime.fromtimestamp(row.created, LIMA).strftime('%d/%m/%Y'), row.state, row.risk)
            for row in db.session.scalars(filtered_cases())]
    if fmt == 'csv':
        output = io.StringIO()
        writer = csv.writer(output)
        writer.writerow(headers)
        writer.writerows([csv_cell(cell) for cell in row] for row in rows)
        data = io.BytesIO(output.getvalue().encode('utf-8-sig'))
        mime = 'text/csv'
    else:
        data = io.BytesIO()
        pdf = SimpleDocTemplate(data, pagesize=landscape(A4), title='MuniFlow · Reporte de expedientes',
                                leftMargin=28, rightMargin=28, topMargin=32, bottomMargin=32)
        style = ParagraphStyle('Cell', fontSize=9, leading=12, splitLongWords=True)
        header_style = ParagraphStyle('Header', parent=style, textColor=colors.white, fontName='Helvetica-Bold')
        cells = [[Paragraph(escape(str(cell)), header_style if index == 0 else style) for cell in row]
                 for index, row in enumerate([headers, *rows])]
        table = Table(cells, colWidths=(125, 158, 118, 115, 65, 94, 65), repeatRows=1, hAlign='LEFT')
        table.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#405F54')),
            ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, colors.HexColor('#F7F5F0')]),
            ('VALIGN', (0, 0), (-1, -1), 'TOP'),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 7),
        ]))
        title = ParagraphStyle('Title', fontSize=18, leading=25, spaceAfter=16, textColor=colors.HexColor('#405F54'))
        pdf.build([Paragraph('MuniFlow · Reporte de expedientes', title), table])
        mime = 'application/pdf'
    data.seek(0)
    return send_file(data, mimetype=mime, download_name=f'expedientes.{fmt}', as_attachment=True)


@bp.get('/auditoria')
@ADMIN
def audit():
    page = max(1, request.args.get('page', 1, type=int))
    events = db.paginate(select(Audit).order_by(Audit.id.desc()), page=page, per_page=40)
    return render_template('audit.html', events=events)


@bp.route('/laboratorio', methods=['GET', 'POST'])
@ADMIN
def laboratory():
    catalog = json.loads((ROOT / 'datasets' / 'catalogo_servicios.json').read_text(encoding='utf-8-sig'))
    services = [entry['servicio'] for entry in catalog]
    areas = [entry['departamento'] for entry in catalog]
    values = {**catalog[0], 'complejidad': 'Moderada', 'dias_activos': 9, 'documentos_recibidos': 2,
              'expedientes_pendientes': 24, 'observaciones': 1}
    sample = SAMPLES[0]
    result_risk = result_cv = None
    if request.method == 'POST':
        kind = request.form.get('action')
        try:
            if kind == 'risk':
                for name, choices in (('servicio', services), ('departamento', areas), ('complejidad', COMPLEXITIES)):
                    values[name] = value(name, 150)
                    if values[name] not in choices:
                        raise ValueError('Selecciona una categoría del catálogo.')
                for name in VARIABLES[3:]:
                    values[name] = integer(name, 0 if name != 'plazo' else 1, 10000)
                result_risk = risk(values)
            elif kind == 'cv':
                sample = value('fragmento', 4000)
                result_cv = classify([{'text': line} for line in sample.splitlines()[:35] if line.strip()])
            else:
                abort(400)
        except ValueError as error:
            flash(str(error), 'error')
        except (OSError, TypeError, AttributeError) as error:
            model_warning('del simulador', error)
            flash('El modelo no está disponible.', 'error')
    metrics = [json.loads((ROOT / 'evaluation' / filename).read_text(encoding='utf-8-sig'))
               for filename in ('metricas_riesgo.json', 'metricas_curriculos.json')]
    return render_template('lab.html', values=values, variables=VARIABLES, services=services, areas=areas,
                           complexities=COMPLEXITIES, sample=sample, samples=zip((
                               'Formación académica', 'Experiencia laboral', 'Habilidades técnicas',
                               'Cursos y certificaciones', 'Otra información'), SAMPLES, strict=True),
                           result_risk=result_risk, result_cv=result_cv, metrics=metrics, charts=CHARTS,
                           categories=metadata()['modelo_curriculos']['categorias'], confidence=LOW_CONFIDENCE)


@bp.get('/laboratorio/graficos/<name>')
@ADMIN
def chart(name):
    if name not in CHARTS:
        abort(404)
    return send_file(ROOT / 'evaluation' / name, mimetype='image/png')
