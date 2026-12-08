from datetime import datetime

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required
from sqlalchemy import select

from . import LIMA
from .curricular import extract_curriculum, review_document
from .documents import analyze, discard, save_pdf, storage_path
from .ml import LOW_CONFIDENCE, metadata, model_warning
from .models import Application, Audit, Document, User, Vacancy, db, now, write_lock
from .pdf import date_label, summary_pdf
from .workflows import application_for, application_scope, application_update, note, roles, value

bp = Blueprint('hiring', __name__, url_prefix='/convocatorias')
CHECKS = ('Pendiente', 'Verificado', 'No acreditado')
TRANSITIONS = {'Presentada': ('En revisión',), 'En revisión': ('Observada', 'Revisión finalizada'),
               'Subsanada': ('En revisión',)}


def is_open(vacancy):
    return vacancy.state == 'Publicada' and now() < vacancy.deadline


def visible_vacancy(vacancy_id):
    vacancy = db.get_or_404(Vacancy, vacancy_id)
    if current_user.role == 'trabajador' and vacancy.reviewer_id != current_user.id:
        abort(404)
    if current_user.role == 'ciudadano' and not is_open(vacancy):
        existing = db.session.scalar(application_scope().where(Application.vacancy_id == vacancy.id))
        if not existing:
            abort(404)
    return vacancy


@bp.get('/')
@login_required
def index():
    query = select(Vacancy).order_by(Vacancy.deadline.desc(), Vacancy.id.desc())
    if current_user.role == 'ciudadano':
        query = query.where(Vacancy.state == 'Publicada', Vacancy.deadline > now())
    elif current_user.role == 'trabajador':
        query = query.where(Vacancy.reviewer_id == current_user.id)
    return render_template('vacancies.html', vacancies=db.session.scalars(query).all(),
                           applications=db.session.scalars(application_scope().order_by(Application.id.desc())).all(),
                           is_open=is_open)


@bp.route('/editar', defaults={'vacancy_id': None}, methods=['GET', 'POST'])
@bp.route('/<int:vacancy_id>/editar', methods=['GET', 'POST'])
@roles('administrador')
def edit(vacancy_id):
    if request.method == 'POST':
        write_lock()
    vacancy = db.get_or_404(Vacancy, vacancy_id) if vacancy_id else None
    if request.method == 'POST':
        try:
            title = value('titulo', 150)
            description = value('descripcion', 2000)
            deadline = int(datetime.fromisoformat(value('fecha_limite', 16)).replace(tzinfo=LIMA).timestamp())
            requirements = list(dict.fromkeys(line.strip() for line in value('requisitos', 2000).splitlines()
                                              if line.strip()))
            if not requirements or len(requirements) > 20 or any(len(item) > 220 for item in requirements):
                raise ValueError('Registra de 1 a 20 requisitos de hasta 220 caracteres, uno por línea.')
            reviewer_id = request.form.get('reviewer', type=int)
            reviewer = db.session.get(User, reviewer_id) if reviewer_id else None
            if reviewer_id and (not reviewer or reviewer.role != 'trabajador' or not reviewer.active):
                raise ValueError('Selecciona un trabajador activo.')
            if vacancy and vacancy.state == 'Publicada' and not reviewer:
                raise ValueError('Una convocatoria publicada requiere un trabajador revisor.')
            if not vacancy:
                vacancy = Vacancy()
                db.session.add(vacancy)
            vacancy.title, vacancy.description, vacancy.deadline = title, description, deadline
            vacancy.requirements, vacancy.reviewer = requirements, reviewer
            db.session.flush()
            note(f'Convocatoria {vacancy.id} guardada')
            db.session.commit()
        except (ValueError, OverflowError, OSError) as error:
            db.session.rollback()
            flash(f'Revisa los datos de la convocatoria. {error}', 'error')
        else:
            return redirect(url_for('hiring.detail', vacancy_id=vacancy.id))
    reviewers = db.session.scalars(select(User).where(User.role == 'trabajador', User.active).order_by(User.names))
    return render_template('vacancy_edit.html', vacancy=vacancy, reviewers=reviewers)


@bp.post('/<int:vacancy_id>/estado')
@roles('administrador')
def state(vacancy_id):
    write_lock()
    vacancy = db.get_or_404(Vacancy, vacancy_id)
    target = request.form.get('state')
    if (vacancy.state, target) not in {('Borrador', 'Publicada'), ('Publicada', 'Cerrada')}:
        abort(409)
    if target == 'Publicada' and (vacancy.deadline <= now() or not vacancy.reviewer or not vacancy.reviewer.active):
        flash('Define una fecha futura y un trabajador activo antes de publicar.', 'error')
    else:
        vacancy.state = target
        note(f'Convocatoria {vacancy.id}: {target}')
        db.session.commit()
    return redirect(url_for('hiring.detail', vacancy_id=vacancy.id))


@bp.route('/<int:vacancy_id>', methods=['GET', 'POST'])
@login_required
def detail(vacancy_id):
    if request.method == 'POST':
        write_lock()
    vacancy = visible_vacancy(vacancy_id)
    applications = db.session.scalars(application_scope().where(Application.vacancy_id == vacancy.id)).all()
    if request.method == 'POST':
        if current_user.role != 'ciudadano':
            abort(403)
        if applications or not is_open(vacancy):
            abort(409)
        application = Application(citizen_id=current_user.id, vacancy=vacancy, requirements=vacancy.requirements)
        db.session.add(application)
        db.session.flush()
        if save_application(application, 'Postulación presentada'):
            return redirect(url_for('hiring.application', application_id=application.id))
    return render_template('vacancy_detail.html', vacancy=vacancy, applications=applications, is_open=is_open)


def save_application(application, message, comment=None):
    key = None
    try:
        filename, key = save_pdf(request.files.get('file'), allow_encrypted=True)
        document = Document(application_id=application.id, key=key, name=filename)
        db.session.add(document)
        analyze(document)
        application_update(application, message, comment, staff=True)
        db.session.commit()
    except ValueError as error:
        db.session.rollback()
        discard(key)
        flash(str(error), 'error')
        return False
    except Exception:
        db.session.rollback()
        discard(key)
        raise
    flash('Currículo recibido.', 'success')
    return True


@bp.get('/postulaciones/<int:application_id>/resumen.pdf')
@login_required
def summary(application_id):
    record = application_for(application_id)
    fields = [
        ('Postulación', record.id), ('Convocatoria', record.vacancy.title),
        ('Participante', record.citizen.full_name), ('Estado', record.state),
        ('Presentación', date_label(record.created)),
    ]
    return summary_pdf(f'postulacion-{record.id}.pdf', 'Resumen de la postulación', fields,
                       (('Requisitos de la convocatoria', record.requirements),))


@bp.route('/postulaciones/<int:application_id>', methods=['GET', 'POST'])
@login_required
def application(application_id):
    if request.method == 'POST':
        write_lock()
    record = application_for(application_id)
    staff = current_user.role != 'ciudadano'
    documents = db.session.scalars(select(Document).where(Document.application_id == record.id)
                                  .order_by(Document.id.desc())).all()
    latest = documents[0] if documents else None
    if request.method == 'POST':
        action = request.form.get('action')
        try:
            if action == 'correct' and not staff:
                if record.state != 'Observada':
                    abort(409)
                comment = value('observacion', 1000)
                record.state, record.checks = 'Subsanada', {}
                save_application(record, 'Postulación subsanada', comment)
            elif action == 'analyze' and staff:
                document = db.session.get(Document, request.form.get('document', type=int))
                if not document or document.application_id != record.id:
                    abort(404)
                analyze(document)
                note('Análisis curricular repetido', application=record, internal=True)
                db.session.commit()
                return redirect(url_for('hiring.application', application_id=application_id, doc=document.id)
                                + '#analisis')
            elif action == 'review' and staff:
                if record.state not in ('En revisión', 'Subsanada'):
                    abort(409)
                checks = {str(index): request.form.get(f'check_{index}', '') for index in range(len(record.requirements))}
                if any(result not in CHECKS for result in checks.values()):
                    abort(400)
                comment = value('observacion', 1000, optional=True)
                record.checks = checks
                note('Comprobaciones manuales guardadas', comment, application=record, internal=True)
                db.session.commit()
            elif action == 'state' and staff:
                target = request.form.get('state')
                if target not in TRANSITIONS.get(record.state, ()):
                    abort(409)
                comment = value('observacion', 1000, optional=target == 'En revisión')
                if target == 'Revisión finalizada' and any(
                    record.checks.get(str(index), 'Pendiente') == 'Pendiente' for index in range(len(record.requirements))
                ):
                    raise ValueError('Completa las comprobaciones manuales antes de finalizar.')
                record.state = target
                application_update(record, f'Postulación: {target}', comment)
                db.session.commit()
            else:
                abort(403)
        except ValueError as error:
            db.session.rollback()
            flash(str(error), 'error')
        return redirect(url_for('hiring.application', application_id=application_id))
    history = select(Audit).where(Audit.application_id == record.id).order_by(Audit.id.desc())
    if not staff:
        history = history.where(Audit.internal.is_(False))
    categories = metadata()['modelo_curriculos']['categorias'] if staff else ()
    requested_doc = request.args.get('doc', type=int)
    single = next((doc for doc in documents if doc.id == requested_doc), latest)
    review = None
    if staff and single:
        try:
            extracted = extract_curriculum(storage_path(single.key))
        except Exception as error:
            model_warning('curricular', error)
            extracted = None
        review = review_document(extracted, single.fragments or [], categories)
    return render_template('application.html', application=record, documents=documents, selected=single,
                           history=db.session.scalars(history).all(), document_review=review,
                           confidence_threshold=LOW_CONFIDENCE,
                           transitions=TRANSITIONS.get(record.state, ()), checks=CHECKS)
