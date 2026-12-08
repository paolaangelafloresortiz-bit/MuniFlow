import csv
import io
from datetime import datetime, timedelta

import pytest
from PIL import Image, ImageDraw
from pypdf import PdfReader
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas
from sqlalchemy import func, select

from app import LIMA, ml
from app.curricular import extract_curriculum, review_document
from app.documents import MANUAL, storage_path
from app.models import (Application, Area, Audit, Case, CaseRequirement, Document, Notice, Rating,
                        RiskAssessment, Service, User, Vacancy, db, now)
from app.workflows import check_deadlines
from conftest import blank_pdf, post, valid_pdf

CURRICULAR_WARNING = (
    'Contenido curricular no concluyente. El documento podría no corresponder a un currículo vitae. '
    'Se recomienda revisar el archivo original.'
)


def create_case(app, client, subject='Solicitud de prueba'):
    with app.app_context():
        service = db.session.scalar(select(Service.id).order_by(Service.id))
    response = post(client, '/expedientes/nuevo', service=service, asunto=subject, descripcion='Texto ficticio.')
    assert response.status_code == 302
    return response.location, int(response.location.rsplit('/', 1)[-1])


def create_vacancy(app, admin):
    with app.app_context():
        reviewer = db.session.scalar(select(User.id).where(User.username == 'agenteuno'))
    deadline = (datetime.now(LIMA) + timedelta(days=5)).strftime('%Y-%m-%dT%H:%M')
    response = post(admin, '/convocatorias/editar', titulo='Archivo municipal ficticio', descripcion='Ejemplo académico.',
                    fecha_limite=deadline, requisitos='Constancia académica\nCertificado de experiencia', reviewer=reviewer)
    assert response.status_code == 302
    assert post(admin, response.location + '/estado', state='Publicada').status_code == 302
    return response.location, int(response.location.rsplit('/', 1)[-1])


def present(app, clients, file_factory=valid_pdf):
    vacancy, _ = create_vacancy(app, clients['admin'])
    response = post(clients['citizen'], vacancy, file=file_factory())
    assert response.status_code == 302
    return vacancy, response.location, int(response.location.rsplit('/', 1)[-1])


def written_pdf(*lines):
    output = io.BytesIO()
    pdf = canvas.Canvas(output)
    for index, line in enumerate(lines):
        pdf.drawString(50, 780 - 22 * index, line)
    pdf.save()
    output.seek(0)
    return output, 'ejemplo.pdf'


def image_only_pdf():
    image = Image.new('RGB', (300, 120), 'white')
    ImageDraw.Draw(image).text((20, 20), 'Currículo escaneado de ejemplo', fill='black')
    output = io.BytesIO()
    pdf = canvas.Canvas(output)
    pdf.drawImage(ImageReader(image), 50, 650)
    pdf.save()
    output.seek(0)
    return output, 'escaneado.pdf'


def test_case_scope_and_staff_risk_visibility(app, clients):
    path, identifier = create_case(app, clients['citizen'], 'Consulta <prueba> & revisión')
    assert clients['citizen'].get(path).status_code == 200
    assert b'Riesgo administrativo' not in clients['citizen'].get(path).data
    assert b'Riesgo administrativo' in clients['worker'].get(path).data
    assert clients['other_worker'].get(path).status_code == 404
    assert clients['other_citizen'].get(path).status_code == 404
    assert clients['admin'].get(path).status_code == 200
    with app.app_context():
        code = db.session.get(Case, identifier).code.encode()
    assert code in clients['worker'].get('/expedientes/').data
    assert code not in clients['other_worker'].get('/expedientes/?view=lista').data
    assert code not in clients['worker'].get('/expedientes/?state=Resuelto').data
    assert clients['worker'].get('/expedientes/nuevo').status_code == 403
    assert clients['citizen'].get('/administracion/reportes').status_code == 403
    pdf_url = path + '/resumen.pdf'
    assert pdf_url.encode() in clients['citizen'].get(path).data
    report = clients['citizen'].get(pdf_url)
    assert report.mimetype == 'application/pdf' and report.headers['Content-Disposition'].startswith('attachment')
    pdf_text = PdfReader(io.BytesIO(report.data)).pages[0].extract_text()
    assert 'Consulta <prueba> & revisión' in pdf_text
    assert 'Riesgo administrativo' not in pdf_text
    assert clients['worker'].get(pdf_url).status_code == 200
    assert clients['other_worker'].get(pdf_url).status_code == 404
    assert clients['other_citizen'].get(pdf_url).status_code == 404


def test_case_attachments_validation_access_and_counting(app, clients):
    path, identifier = create_case(app, clients['citizen'])
    action = path + '/accion'
    citizen = clients['citizen']
    invalid = post(citizen, action, action='upload', requirement=1, file=(io.BytesIO(b'falso'), 'falso.pdf'))
    assert invalid.status_code == 302
    for name in ('solicitud.pdf', 'correccion.pdf'):
        assert post(citizen, action, action='upload', requirement=1, file=valid_pdf(name)).status_code == 302
    with app.app_context():
        documents = db.session.scalars(select(Document).where(Document.case_id == identifier)
                                       .order_by(Document.id.desc())).all()
        latest = documents[0].id
        assert len(documents) == 2
        result = db.session.scalar(select(RiskAssessment).where(RiskAssessment.case_id == identifier)
                                   .order_by(RiskAssessment.id.desc()))
        assert result.inputs['documentos_recibidos'] == 1
        assert result.probability is not None
    url = f'/archivos/{latest}'
    assert citizen.get(url).mimetype == 'application/pdf'
    assert clients['worker'].get(url + '?ver=1').headers['Content-Disposition'].startswith('inline')
    assert clients['other_worker'].get(url).status_code == 404
    assert clients['other_citizen'].get(url).status_code == 404
    assert post(clients['worker'], action, action='review', requirement=1, document=latest,
                estado='Observado', observacion='Adjuntar una copia legible.').status_code == 302
    with app.app_context():
        assert db.session.get(Document, latest).state == 'Observado'
        assert db.session.get(CaseRequirement, (identifier, 1)).state == 'Observado'
    assert post(citizen, action, action='upload', requirement=1, file=valid_pdf()).status_code == 302
    with app.app_context():
        assert db.session.get(CaseRequirement, (identifier, 1)).state == 'Pendiente'


def test_transitions_subsanation_and_rating(app, clients):
    path, identifier = create_case(app, clients['citizen'])
    action = path + '/accion'
    worker, citizen = clients['worker'], clients['citizen']
    assert post(worker, action, action='state', estado='Resuelto', observacion='Directo').status_code == 409
    assert post(citizen, action, action='state', estado='En revisión').status_code == 403
    assert post(worker, action, action='state', estado='En revisión').status_code == 302
    assert post(worker, action, action='state', estado='Observado').status_code == 302
    with app.app_context():
        assert db.session.get(Case, identifier).state == 'En revisión'
    post(worker, action, action='state', estado='Observado', observacion='Incluir la constancia.')
    post(citizen, action, action='correct', observacion='Se presenta la constancia solicitada.')
    post(worker, action, action='state', estado='En proceso')
    post(worker, action, action='state', estado='Resuelto', observacion='Documentación comprobada.')
    assert post(worker, action, action='state', estado='Observado', observacion='Terminal').status_code == 409
    assert post(citizen, action, action='rate', valoracion=5, comentario='Buena atención.').status_code == 302
    assert post(citizen, action, action='rate', valoracion=4).status_code == 409
    with app.app_context():
        assert db.session.get(Rating, identifier).score == 5
        assert db.session.get(Case, identifier).observations == 1
        actions = list(db.session.scalars(select(Audit.action).where(Audit.case_id == identifier)))
        assert {'Subsanación presentada', 'Estado: Resuelto', 'Atención valorada'} <= set(actions)


def test_worker_rejection_proposal_requires_admin_confirmation(app, clients):
    path, identifier = create_case(app, clients['citizen'])
    admin, worker, citizen = clients['admin'], clients['worker'], clients['citizen']
    action = path + '/accion'
    post(worker, action, action='state', estado='En revisión')
    assert post(worker, action, action='state', estado='Rechazado', observacion='Justificación interna').status_code == 302
    assert 'Justificación interna' not in citizen.get(path).get_data(as_text=True)
    with app.app_context():
        assert db.session.get(Case, identifier).state == 'En revisión'
    post(admin, action, action='state', estado='Rechazado', observacion='Justificación de la decisión.')
    assert 'Justificación de la decisión.' in citizen.get(path).get_data(as_text=True)
    with app.app_context():
        assert db.session.get(Case, identifier).state == 'Rechazado'


def test_deadline_notifications_deduplicate_and_exclude_closed(app, clients):
    _, first = create_case(app, clients['citizen'])
    _, second = create_case(app, clients['citizen'])
    with app.app_context():
        case, terminal = db.session.get(Case, first), db.session.get(Case, second)
        case.due = terminal.due = now() - 60
        terminal.state = 'Resuelto'
        for evaluation in db.session.scalars(select(RiskAssessment)):
            evaluation.created -= 86400
        db.session.commit()
        check_deadlines()
        check_deadlines()
        refreshed = list(db.session.scalars(select(RiskAssessment.case_id).where(RiskAssessment.created > now() - 60)))
        assert refreshed == [first]
        matching = db.session.scalars(select(Notice).where(Notice.message.contains('Plazo de referencia'))).all()
        assert matching and {item.case_id for item in matching} == {first}
        assert len({item.user_id for item in matching}) == len(matching)
        notice = next(item.id for item in matching if item.user_id == case.citizen_id)
    assert clients['citizen'].get('/notificaciones/contador').json['count'] >= 2
    assert clients['other_citizen'].post(f'/notificaciones/{notice}/leer').status_code == 400
    assert post(clients['other_citizen'], f'/notificaciones/{notice}/leer').status_code == 404
    assert post(clients['citizen'], f'/notificaciones/{notice}/leer').status_code == 302
    with app.app_context():
        assert db.session.get(Notice, notice).read


def test_failure_leaves_expense_pending(app, clients, monkeypatch):
    def unavailable(_):
        raise ValueError('fallo simulado')

    monkeypatch.setattr('app.workflows.risk', unavailable)
    _, identifier = create_case(app, clients['citizen'])
    with app.app_context():
        assert db.session.get(Case, identifier).risk == 'Pendiente'
        record = db.session.scalar(select(RiskAssessment).where(RiskAssessment.case_id == identifier))
        assert record.probability is None


def test_reports_use_filters_and_formula_safe_csv(app, clients):
    admin = clients['admin']
    create_case(app, clients['citizen'], '=1+2')
    create_case(app, clients['citizen'], 'Otro asunto')
    base = '/administracion/reportes'
    assert admin.get(base + '?q=1%2B2').status_code == 200
    csv_response = admin.get(base + '/csv?q=1%2B2')
    rows = list(csv.reader(io.StringIO(csv_response.data.decode('utf-8-sig'))))
    assert len(rows) == 2 and rows[1][1] == "'=1+2"
    pdf = admin.get(base + '/pdf?q=1%2B2')
    assert pdf.mimetype == 'application/pdf'
    assert 'Otro asunto' not in PdfReader(io.BytesIO(pdf.data)).pages[0].extract_text()
    assert clients['worker'].get(base + '/csv').status_code == 403
    assert clients['other_citizen'].get(base + '/pdf').status_code == 403


def test_model_signatures_predictions_and_lab(app, clients):
    risk_model = ml.load_model('modelo_riesgo')
    cv_model = ml.load_model('modelo_curriculos')
    assert type(risk_model.steps[-1][1]).__name__ == 'LogisticRegression'
    assert tuple(risk_model.feature_names_in_) == ml.VARIABLES
    assert type(cv_model.steps[0][1]).__name__ == 'TfidfVectorizer'
    assert type(cv_model.steps[-1][1]).__name__ == 'MultinomialNB'
    assert list(cv_model.classes_) == ml.metadata()['modelo_curriculos']['categorias']
    inputs = dict(zip(ml.VARIABLES, ('Licencia comercial', 'Desarrollo Económico', 'Moderada', 15, 5, 6, 3, 10, 1),
                      strict=True))
    probability, level = ml.risk(inputs)
    assert 0 <= probability <= 1
    assert level == ('Bajo' if probability < .35 else 'Moderado' if probability < .65 else 'Alto')
    fragment = {'text': 'Experiencia laboral como analista administrativo durante tres años.', 'page': 1}
    found = ml.classify([fragment])[0]
    assert found['category'] == 'Experiencia laboral'
    assert found['page'] == 1 and 0 < found['probability'] <= 1
    path = '/administracion/laboratorio'
    admin = clients['admin']
    assert admin.get(path).status_code == 200
    assert post(admin, path, action='risk', **inputs).status_code == 200
    assert b'Experiencia laboral' in post(admin, path, action='cv', fragmento=fragment['text']).data
    assert admin.get(path + '/graficos/matriz_curriculos.png').mimetype == 'image/png'
    assert clients['citizen'].get(path + '/graficos/matriz_curriculos.png').status_code == 403


def test_cv_is_analyzed_only_staff_sees_fragments_and_checks_are_manual(app, clients):
    vacancy, path, identifier = present(app, clients)
    citizen, worker = clients['citizen'], clients['worker']
    assert post(citizen, vacancy, file=valid_pdf()).status_code == 409
    assert clients['other_citizen'].get(path).status_code == 404
    assert clients['other_worker'].get(path).status_code == 404
    assert 'Análisis curricular' not in citizen.get(path).get_data(as_text=True)
    reviewed = worker.get(path).get_data(as_text=True)
    assert 'Análisis curricular' in reviewed and 'Se observan indicios curriculares' in reviewed
    assert CURRICULAR_WARNING not in reviewed
    assert '<dt>Fragmentos analizados</dt><dd>6</dd>' in reviewed
    assert '<details class="fragment-group">' in reviewed
    assert '<details class="fragment-group" open>' not in reviewed
    assert 'Ver PDF original' in reviewed and 'Descargar PDF original' in reviewed
    assert 'Resumen documental' not in citizen.get(path).get_data(as_text=True)
    summary_url = path + '/resumen.pdf'
    assert summary_url.encode() in citizen.get(path).data
    download = citizen.get(summary_url)
    assert download.mimetype == 'application/pdf'
    text = PdfReader(io.BytesIO(download.data)).pages[0].extract_text()
    assert 'Archivo municipal ficticio' in text and 'Constancia académica' in text
    assert 'clasificación' not in text
    assert worker.get(summary_url).status_code == 200
    assert clients['other_worker'].get(summary_url).status_code == 404
    assert clients['other_citizen'].get(summary_url).status_code == 404
    with app.app_context():
        doc = db.session.scalar(select(Document).where(Document.application_id == identifier))
        assert doc.analysis == 'Analizado'
        assert len(doc.fragments) == 6
        assert all(fragment['page'] == 1 and fragment['category'] in ml.load_model('modelo_curriculos').classes_
                   for fragment in doc.fragments)
        assert db.session.get(Application, identifier).checks == {}
        link = f'/archivos/{doc.id}'
        doc_id = doc.id
        low_count = sum(fragment['low'] for fragment in doc.fragments)
        first_category = doc.fragments[0]['category']
    assert f'{low_count / 6:.1%}'.replace('%', ' %') in reviewed
    assert 'Fragmentos por categoría' in reviewed
    filtered = worker.get(path, query_string={'categoria': first_category}).get_data(as_text=True)
    assert '<dt>Fragmentos analizados</dt><dd>6</dd>' in filtered
    assert '<details class="fragment-group" open>' in filtered
    assert clients['other_worker'].get(link).status_code == 404
    assert worker.get(link).status_code == 200
    repeated = post(worker, path, action='analyze', document=doc_id)
    assert repeated.location == f'{path}?doc={doc_id}#analisis'
    post(worker, path, action='state', state='En revisión')
    post(worker, path, action='state', state='Revisión finalizada', observacion='Sin comprobaciones')
    with app.app_context():
        assert db.session.get(Application, identifier).state == 'En revisión'
    assert post(worker, path, action='review', check_0='Verificado', check_1='No acreditado',
                observacion='Se revisaron los documentos de forma manual').status_code == 302
    post(worker, path, action='state', state='Revisión finalizada', observacion='Comprobación finalizada.')
    with app.app_context():
        application = db.session.get(Application, identifier)
        assert application.state == 'Revisión finalizada'
        assert application.checks == {'0': 'Verificado', '1': 'No acreditado'}


@pytest.mark.parametrize('make_pdf', [
    pytest.param(blank_pdf, id='sin-contenido'),
    pytest.param(lambda: blank_pdf(encrypted=True), id='cifrado'),
    pytest.param(image_only_pdf, id='solo-imagen'),
])
def test_cv_without_extractable_text_requires_manual_review(app, clients, make_pdf):
    _, path, identifier = present(app, clients, make_pdf)
    reviewed = clients['admin'].get(path).get_data(as_text=True)
    assert MANUAL in reviewed and 'Sin texto extraíble' in reviewed
    assert CURRICULAR_WARNING in reviewed
    assert '<dt>Fragmentos analizados</dt><dd>0</dd>' in reviewed
    assert 'Sin clasificaciones para calcular el porcentaje' in reviewed
    with app.app_context():
        doc = db.session.scalar(select(Document).where(Document.application_id == identifier))
        assert doc.fragments == []
        assert doc.analysis == MANUAL


def test_academic_document_keeps_classifications_and_warns_at_any_confidence(app, clients):
    _, path, identifier = present(app, clients, lambda: written_pdf(
        'Informe de investigación sobre aguas superficiales',
        '1. Introducción',
        'El proyecto describe la calidad del agua en cinco zonas urbanas.',
        '2. Metodología',
        'Se tomaron muestras durante seis semanas y se registró su composición.',
        '3. Resultados',
        'Los resultados muestran variaciones entre los lugares de observación.',
        '4. Conclusiones',
        'El estudio recomienda replicar el muestreo en otras estaciones.',
    ))
    reviewed = clients['worker'].get(path).get_data(as_text=True)
    assert 'Pertinencia no concluyente' in reviewed and CURRICULAR_WARNING in reviewed
    assert 'Se tomaron muestras' in reviewed and 'Fragmentos por categoría' in reviewed
    with app.app_context():
        doc = db.session.scalar(select(Document).where(Document.application_id == identifier))
        extracted = extract_curriculum(storage_path(doc.key))
        high_confidence = [dict(item, low=False, probability=0.97) for item in doc.fragments]
        result = review_document(extracted, high_confidence, ml.metadata()['modelo_curriculos']['categorias'])
        assert result['low'] == 0 and result['share'] == 0
        assert sum(map(len, result['groups'].values())) == len(doc.fragments) > 0
        assert result['academic_count'] == 4 and result['show_warning']
        record = db.session.get(Application, identifier)
        assert record.state == 'Presentada' and record.checks == {}


def test_short_document_warns_even_when_some_text_can_be_classified(app, clients):
    _, path, identifier = present(app, clients, lambda: written_pdf(
        'Experiencia laboral en un archivo municipal.',
    ))
    reviewed = clients['admin'].get(path).get_data(as_text=True)
    assert 'Texto insuficiente' in reviewed and CURRICULAR_WARNING in reviewed
    assert '<dt>Fragmentos analizados</dt><dd>1</dd>' in reviewed
    assert 'Experiencia laboral en un archivo municipal.' in reviewed
    with app.app_context():
        assert db.session.get(Application, identifier).state == 'Presentada'


def test_cv_subsanation_reanalyzes_and_retains_previous_document(app, clients):
    _, path, identifier = present(app, clients, blank_pdf)
    worker, citizen = clients['worker'], clients['citizen']
    post(worker, path, action='state', state='En revisión')
    post(worker, path, action='state', state='Observada', observacion='Presentar un PDF con texto.')
    assert post(citizen, path, action='correct', observacion='Documento actualizado.', file=valid_pdf()).status_code == 302
    with app.app_context():
        docs = db.session.scalars(select(Document).where(Document.application_id == identifier)
                                 .order_by(Document.id)).all()
        assert [doc.analysis for doc in docs] == [MANUAL, 'Analizado']
        assert db.session.get(Application, identifier).state == 'Subsanada'
        old_id = docs[0].id
    repeated = post(worker, path, action='analyze', document=old_id)
    assert repeated.location == f'{path}?doc={old_id}#analisis'
    assert 'Sin texto extraíble' in worker.get(repeated.location).get_data(as_text=True)


def test_catalog_cli_and_seed_idempotence(app, clients):
    runner = app.test_cli_runner()
    assert runner.invoke(args=['init-db']).exit_code == 0
    with app.app_context():
        assert db.session.scalar(select(func.count()).select_from(Service)) == 8
        area = db.session.scalar(select(Area.id).order_by(Area.id))
    admin = clients['admin']
    assert admin.get('/administracion/catalogo/areas?q=Econ').status_code == 200
    assert admin.get(f'/administracion/catalogo/areas/{area}').status_code == 200
    post(admin, f'/administracion/catalogo/areas/{area}/estado')
    with app.app_context():
        assert db.session.get(Area, area).active
    seeded = runner.invoke(args=['seed-demo'])
    assert seeded.exit_code == 0, seeded.output
    assert runner.invoke(args=['seed-demo']).exit_code == 0
    assert runner.invoke(args=['reevaluate-cases']).exit_code == 0
    with app.app_context():
        assert db.session.scalar(select(func.count()).select_from(Case)) == 30
        assert len(set(db.session.scalars(select(Case.risk)).all()) - {'Pendiente'}) >= 2
        assert db.session.scalar(select(func.count()).select_from(Vacancy)) == 2
        assert db.session.scalar(select(func.count()).select_from(Application)) == 4
        assert db.session.scalar(select(func.count()).select_from(User).where(User.demo)) == 12
    result = runner.invoke(args=['change-demo-email', 'ciudadano1', 'autorizado@example.com'])
    assert result.exit_code == 0, result.output
    assert runner.invoke(args=['change-demo-email', 'adminprueba', 'otro@example.com']).exit_code != 0
    assert admin.get('/administracion/auditoria').status_code == 200
