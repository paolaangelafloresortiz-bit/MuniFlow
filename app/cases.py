import secrets

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required
from sqlalchemy import or_, select
from sqlalchemy.orm import joinedload

from .documents import discard, save_pdf
from .ml import RISK_LEVELS
from .models import (Area, Audit, Case, CaseRequirement, CLOSED_STATES, COMPLEXITIES, Document, DOCUMENT_STATES,
                     OPEN_STATES, Rating, RiskAssessment, Service, STATES, db, now, write_lock)
from .pdf import date_label, summary_pdf
from .workflows import assess, assess_open, case_for, case_scope, case_update, integer, note, value

bp = Blueprint('cases', __name__, url_prefix='/expedientes')

TRANSITIONS = {
    'Registrado': ('En revisión',),
    'En revisión': ('Observado', 'En proceso'),
    'Observado': ('En revisión', 'En proceso'),
    'En proceso': ('Observado', 'Resuelto'),
}


def filtered_cases():
    query = case_scope().options(joinedload(Case.area), joinedload(Case.service), joinedload(Case.citizen))
    search = request.args.get('q', '').strip()[:150]
    if search:
        query = query.where(or_(Case.code.icontains(search, autoescape=True),
                                Case.subject.icontains(search, autoescape=True)))
    for name, column in (('service', Case.service_id), ('area', Case.area_id)):
        number = request.args.get(name, type=int)
        if number:
            query = query.where(column == number)
    if request.args.get('state') in STATES:
        query = query.where(Case.state == request.args['state'])
    if current_user.role != 'ciudadano' and request.args.get('risk') in RISK_LEVELS:
        query = query.where(Case.risk == request.args['risk'])
    return query.order_by(Case.created.desc(), Case.id.desc())


def filter_options():
    scope = case_scope().with_only_columns(Case.area_id)
    areas = select(Area).where(Area.id.in_(scope)) if current_user.role == 'ciudadano' else select(Area)
    if current_user.role == 'trabajador':
        areas = areas.where(Area.id == current_user.area_id)
    services = select(Service)
    if current_user.role != 'administrador':
        services = services.where(Service.id.in_(case_scope().with_only_columns(Case.service_id)))
    return dict(areas=db.session.scalars(areas.order_by(Area.name)).all(),
                services=db.session.scalars(services.order_by(Service.name)).all(),
                states=STATES, risks=RISK_LEVELS)


def new_case(service, citizen_id, subject, description, created=None, state='Registrado'):
    created = created if created is not None else now()
    case = Case(code=f'MF-{secrets.token_hex(6).upper()}', citizen_id=citizen_id, service=service,
                area=service.area, model_service=service.model_name or service.name,
                model_area=service.area.model_name or service.area.name, subject=subject,
                description=description, created=created, due=created + service.days * 86400,
                days=service.days, requirements=service.requirements, state=state)
    db.session.add(case)
    db.session.flush()
    db.session.add_all(CaseRequirement(case_id=case.id, number=index)
                       for index in range(1, case.requirements + 1))
    return case


@bp.get('/')
@login_required
def board():
    rows = db.session.scalars(filtered_cases()).all()
    return render_template('board.html', cases=rows, listed=request.args.get('view') == 'lista', **filter_options())


@bp.route('/nuevo', methods=['GET', 'POST'])
@login_required
def create():
    if current_user.role != 'ciudadano':
        abort(403)
    if request.method == 'POST':
        write_lock()
        service = db.session.get(Service, request.form.get('service', type=int))
        if not service or not service.active or not service.area.active:
            flash('Selecciona un servicio habilitado.', 'error')
        else:
            try:
                case = new_case(service, current_user.id, value('asunto', 150), value('descripcion', 2000))
            except ValueError as error:
                flash(str(error), 'error')
            else:
                case_update(case, 'Expediente registrado', notify_staff=True)
                assess_open(case.area_id)
                db.session.commit()
                flash('Solicitud registrada. Puedes adjuntar los PDF en el detalle.', 'success')
                return redirect(url_for('cases.detail', case_id=case.id))
    services = db.session.scalars(select(Service).join(Area).where(Service.active, Area.active).order_by(Service.name))
    return render_template('case_new.html', services=services)


@bp.get('/<int:case_id>/resumen.pdf')
@login_required
def summary(case_id):
    case = case_for(case_id)
    fields = [
        ('Código', case.code), ('Estado', case.state), ('Solicitante', case.citizen.full_name),
        ('Servicio', case.service.name), ('Área', case.area.name), ('Registro', date_label(case.created)),
        ('Vencimiento de referencia', date_label(case.due)), ('Requisitos', case.requirements),
    ]
    return summary_pdf(f'{case.code}.pdf', 'Resumen del expediente', fields, (
        ('Asunto', [case.subject]),
        ('Descripción', [case.description]),
        ('Plazo', ['La fecha de vencimiento es una referencia simulada del prototipo.']),
    ))


@bp.get('/<int:case_id>')
@login_required
def detail(case_id):
    case = case_for(case_id)
    staff = current_user.role != 'ciudadano'
    history = select(Audit).where(Audit.case_id == case.id).order_by(Audit.id.desc())
    evaluation = None
    if staff:
        evaluation = db.session.scalar(select(RiskAssessment).where(RiskAssessment.case_id == case.id)
                                       .order_by(RiskAssessment.id.desc()).limit(1))
    else:
        history = history.where(Audit.internal.is_(False))
    requirements = db.session.scalars(select(CaseRequirement).where(CaseRequirement.case_id == case.id)
                                     .order_by(CaseRequirement.number)).all()
    documents = db.session.scalars(select(Document).where(Document.case_id == case.id)
                                  .order_by(Document.id.desc())).all()
    return render_template('case_detail.html', case=case, history=db.session.scalars(history).all(),
                           requirements=requirements, documents=documents, evaluation=evaluation,
                           distinct_documents=len({document.requirement for document in documents}),
                           transitions=TRANSITIONS.get(case.state, ()), open_case=case.state in OPEN_STATES,
                           rating=db.session.get(Rating, case.id), document_states=DOCUMENT_STATES,
                           complexities=COMPLEXITIES)


def transition(case):
    target = value('estado', 24)
    reason = value('observacion', 1000, optional=target not in ('Observado', 'Resuelto', 'Rechazado'))
    role = current_user.role
    if target == 'Rechazado':
        if case.state == 'Registrado':
            abort(409)
        if role == 'trabajador':
            case.rejection = reason
            case_update(case, 'Propuesta de rechazo', reason, notify_staff=True, internal=True)
            return
    elif target not in TRANSITIONS.get(case.state, ()):
        abort(409)
    case.state = target
    case.rejection = None
    if target == 'Observado':
        case.observations += 1
    case_update(case, f'Estado: {target}', reason)


def review(case):
    requirement = db.session.get(CaseRequirement, (case.id, request.form.get('requirement', type=int)))
    state = value('estado', 12)
    reason = value('observacion', 1000, optional=state != 'Observado')
    if not requirement or state not in DOCUMENT_STATES:
        abort(400)
    document_id = request.form.get('document', type=int)
    if document_id:
        doc = db.session.get(Document, document_id)
        if not doc or doc.case_id != case.id or doc.requirement != requirement.number:
            abort(404)
        doc.state, doc.note = state, reason
        latest = db.session.scalar(select(Document.id).where(
            Document.case_id == case.id, Document.requirement == requirement.number
        ).order_by(Document.id.desc()).limit(1))
        if latest == doc.id:
            requirement.state, requirement.note = state, reason
    else:
        requirement.state, requirement.note = state, reason
    case_update(case, f'Revisión del requisito {requirement.number}: {state}', reason)


@bp.post('/<int:case_id>/accion')
@login_required
def action(case_id):
    write_lock()
    case = case_for(case_id)
    role = current_user.role
    action_name = request.form.get('action')
    uploaded_key = None
    try:
        if action_name == 'rate':
            if role != 'ciudadano':
                abort(403)
            if case.state not in CLOSED_STATES or db.session.get(Rating, case.id):
                abort(409)
            db.session.add(Rating(case_id=case.id, score=integer('valoracion', 1, 5),
                                  comment=value('comentario', 500, optional=True)))
            note('Atención valorada', case=case)
        elif case.state not in OPEN_STATES:
            abort(409)
        elif action_name == 'upload' and role == 'ciudadano':
            requirement_number = integer('requirement', 1, case.requirements)
            requirement = db.session.get(CaseRequirement, (case.id, requirement_number))
            if requirement.state == 'Validado':
                abort(409)
            filename, uploaded_key = save_pdf(request.files.get('file'))
            db.session.add(Document(case_id=case.id, requirement=requirement_number, name=filename, key=uploaded_key))
            requirement.state, requirement.note = 'Pendiente', None
            if case.rejection:
                case.rejection = None
                note('Propuesta de rechazo retirada al recibir un documento', case=case, internal=True)
            case_update(case, f'PDF adjuntado al requisito {requirement_number}', notify_staff=True)
            assess(case)
        elif action_name == 'correct' and role == 'ciudadano':
            if case.state != 'Observado':
                abort(409)
            reason = value('observacion', 1000)
            case.state, case.rejection = 'En revisión', None
            case_update(case, 'Subsanación presentada', reason, notify_staff=True)
        elif action_name == 'state' and role != 'ciudadano':
            previous_observations = case.observations
            transition(case)
            if case.state in CLOSED_STATES:
                assess_open(case.area_id)
            elif case.observations != previous_observations:
                assess(case)
        elif action_name == 'review' and role != 'ciudadano':
            review(case)
        elif action_name == 'complexity' and role != 'ciudadano':
            complexity = value('complejidad', 20)
            if complexity not in COMPLEXITIES:
                abort(400)
            if case.complexity != complexity:
                case.complexity = complexity
                note('Complejidad actualizada', complexity, case=case, internal=True)
                assess(case)
        else:
            abort(403)
        db.session.commit()
    except ValueError as error:
        db.session.rollback()
        discard(uploaded_key)
        flash(str(error), 'error')
    except Exception:
        db.session.rollback()
        discard(uploaded_key)
        raise
    else:
        flash('Operación registrada.', 'success')
    return redirect(url_for('cases.detail', case_id=case.id))
