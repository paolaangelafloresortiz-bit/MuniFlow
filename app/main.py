from flask import Blueprint, abort, flash, g, jsonify, redirect, render_template, request, url_for
from flask_login import current_user, login_required
from flask_wtf.csrf import generate_csrf
from sqlalchemy import func, select, text
from sqlalchemy.exc import SQLAlchemyError

from .documents import serve
from .models import Application, Case, Document, Notice, OPEN_STATES, db, now, write_lock
from .workflows import application_for, application_scope, case_for, case_scope

bp = Blueprint('main', __name__)


@bp.get('/health')
def health():
    try:
        db.session.execute(text('SELECT 1 FROM user LIMIT 1'))
    except SQLAlchemyError:
        return jsonify(status='no disponible', sqlite=False), 503
    return jsonify(status='ok', sqlite=True)


@bp.get('/')
def dashboard():
    if not current_user.is_authenticated:
        return redirect(url_for('auth.sign_in'))
    case_query = case_scope()
    stats = dict(db.session.execute(case_scope(select(Case.state, func.count(Case.id))).group_by(Case.state)).all())
    recent_cases = db.session.scalars(case_query.order_by(Case.created.desc(), Case.id.desc()).limit(5)).all()
    recent_apps = db.session.scalars(application_scope().order_by(Application.id.desc()).limit(4)).all()
    overdue = db.session.scalar(case_scope(select(func.count()).select_from(Case)).where(
        Case.state.in_(OPEN_STATES), Case.due < now()))
    return render_template('dashboard.html', stats=stats, total=sum(stats.values()),
                           opened=sum(stats.get(state, 0) for state in OPEN_STATES),
                           overdue=overdue, cases=recent_cases, applications=recent_apps)


def notice_scope():
    from sqlalchemy import or_

    return select(Notice).where(
        Notice.user_id == current_user.id,
        or_(Notice.case_id.is_(None), Notice.case_id.in_(case_scope().with_only_columns(Case.id))),
        or_(Notice.application_id.is_(None),
            Notice.application_id.in_(application_scope().with_only_columns(Application.id))),
    )


@bp.get('/notificaciones')
@login_required
def notices():
    rows = db.session.scalars(notice_scope().order_by(Notice.id.desc()).limit(150)).all()
    return render_template('notices.html', notices=rows)


@bp.get('/notificaciones/contador')
def notice_count():
    if not current_user.is_authenticated:
        return jsonify(active=False), 401
    count = db.session.scalar(select(func.count()).select_from(notice_scope().where(Notice.read.is_(False)).subquery()))
    return jsonify(active=True, count=count, deadline=g.deadline, now=now(), csrf=generate_csrf())


@bp.post('/notificaciones/<int:notice_id>/leer')
@login_required
def read(notice_id):
    write_lock()
    notice = db.session.scalar(notice_scope().where(Notice.id == notice_id))
    if not notice:
        abort(404)
    notice.read = True
    db.session.commit()
    flash('Aviso marcado como leído.', 'success')
    return redirect(url_for('main.notices'))


@bp.get('/archivos/<int:document_id>')
@login_required
def document(document_id):
    doc = db.get_or_404(Document, document_id)
    if doc.case_id:
        case_for(doc.case_id)
    elif doc.application_id:
        application_for(doc.application_id)
    else:
        abort(404)
    return serve(doc.key, doc.name, 'application/pdf', attachment=request.args.get('ver') != '1')


@bp.get('/proyecto')
def about():
    return render_template('about.html')
