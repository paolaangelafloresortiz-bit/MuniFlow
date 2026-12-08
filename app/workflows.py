from functools import wraps

from flask import abort, request
from flask_login import current_user, login_required
from sqlalchemy import func, select

from . import LIMA
from .ml import model_warning, risk
from .models import (Application, Audit, Case, Document, Notice, OPEN_STATES, RiskAssessment,
                     User, db, now, write_lock)


def roles(*allowed):
    def decorator(view):
        @wraps(view)
        @login_required
        def checked(*args, **kwargs):
            if current_user.role not in allowed:
                abort(403)
            return view(*args, **kwargs)
        return checked
    return decorator


def case_scope(query=None):
    if query is None:
        query = select(Case)
    if current_user.role == 'ciudadano':
        return query.where(Case.citizen_id == current_user.id)
    if current_user.role == 'trabajador':
        return query.where(Case.area_id == current_user.area_id)
    return query


def case_for(case_id):
    case = db.session.scalar(case_scope().where(Case.id == case_id))
    if case is None:
        abort(404)
    return case


def application_scope(query=None):
    from .models import Vacancy

    if query is None:
        query = select(Application)
    if current_user.role == 'ciudadano':
        return query.where(Application.citizen_id == current_user.id)
    if current_user.role == 'trabajador':
        return query.join(Vacancy).where(Vacancy.reviewer_id == current_user.id)
    return query


def application_for(application_id):
    application = db.session.scalar(application_scope().where(Application.id == application_id))
    if application is None:
        abort(404)
    return application


def note(action, text=None, *, case=None, application=None, internal=False):
    actor_id = current_user.id if current_user and current_user.is_authenticated else None
    db.session.add(Audit(actor_id=actor_id, case_id=case.id if case else None,
                         application_id=application.id if application else None, action=action,
                         note=text, internal=internal))


def notify(message, *, case=None, application=None, citizen=True, staff=False):
    users = set()
    if citizen:
        users.add((case or application).citizen_id)
    if staff:
        from sqlalchemy import or_

        filters = User.role == 'administrador'
        if case:
            filters = or_(filters, (User.role == 'trabajador') & (User.area_id == case.area_id))
        if application and application.vacancy.reviewer_id:
            filters = or_(filters, (User.role == 'trabajador') & (User.id == application.vacancy.reviewer_id))
        users.update(db.session.scalars(select(User.id).where(User.active, filters)))
    db.session.add_all([Notice(user_id=uid, message=message, case_id=case.id if case else None,
                               application_id=application.id if application else None) for uid in users])


def case_update(case, action, text=None, *, notify_staff=False, internal=False):
    note(action, text, case=case, internal=internal)
    notify(f'{case.code} · {action}', case=case, citizen=not internal, staff=notify_staff)


def application_update(application, action, text=None, *, staff=False):
    note(action, text, application=application)
    notify(action, application=application, staff=staff)


def local_day(timestamp):
    from datetime import datetime

    return datetime.fromtimestamp(timestamp, LIMA).date()


def assess(case):
    stamp = now()
    received = db.session.scalar(select(func.count(func.distinct(Document.requirement))).where(
        Document.case_id == case.id))
    load = db.session.scalar(select(func.count()).select_from(Case).where(
        Case.area_id == case.area_id, Case.state.in_(OPEN_STATES)))
    inputs = dict(servicio=case.model_service, departamento=case.model_area, complejidad=case.complexity,
                  plazo=case.days, requisitos=case.requirements,
                  dias_activos=max(0, (local_day(stamp) - local_day(case.created)).days),
                  documentos_recibidos=received, expedientes_pendientes=load, observaciones=case.observations)
    previous = case.risk
    try:
        probability, case.risk = risk(inputs)
    except Exception as error:
        model_warning('administrativa', error)
        probability, case.risk = None, 'Pendiente'
    db.session.add(RiskAssessment(case_id=case.id, created=stamp, inputs=inputs,
                                  probability=probability, result=case.risk))
    if case.state in OPEN_STATES and case.risk == 'Alto' and previous != 'Alto':
        notify(f'{case.code} · Riesgo administrativo alto', case=case, citizen=False, staff=True)


def assess_open(area_id=None):
    query = select(Case).where(Case.state.in_(OPEN_STATES))
    if area_id is not None:
        query = query.where(Case.area_id == area_id)
    for case in db.session.scalars(query):
        assess(case)


def check_deadlines():
    from datetime import datetime, time

    write_lock()
    stamp = now()
    today_start = int(datetime.combine(local_day(stamp), time.min, tzinfo=LIMA).timestamp())
    opened = select(Case).where(Case.state.in_(OPEN_STATES))
    evaluated_today = select(RiskAssessment.id).where(
        RiskAssessment.case_id == Case.id, RiskAssessment.created >= today_start).exists()
    for case in db.session.scalars(opened.where(~evaluated_today)):
        assess(case)
    for case in db.session.scalars(opened.where(Case.due < stamp, Case.overdue_notice.is_(False))):
        case.overdue_notice = True
        notify(f'{case.code} · Plazo de referencia vencido', case=case, staff=True)
    db.session.commit()


def value(name, maximum, *, optional=False):
    result = request.form.get(name, '').strip()
    if len(result) > maximum or (not result and not optional):
        raise ValueError(f'Revisa el campo «{name.replace("_", " ")}» (máximo {maximum} caracteres).')
    return result


def integer(name, minimum, maximum):
    result = request.form.get(name, type=int)
    if result is None or not minimum <= result <= maximum:
        raise ValueError(f'El campo «{name.replace("_", " ")}» debe estar entre {minimum} y {maximum}.')
    return result
