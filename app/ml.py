import json
from functools import lru_cache
from importlib.metadata import version

import joblib
import pandas as pd
from flask import current_app
from sklearn.compose import ColumnTransformer
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.linear_model import LogisticRegression
from sklearn.naive_bayes import MultinomialNB
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import OneHotEncoder, StandardScaler

from . import ROOT

VARIABLES = ('servicio', 'departamento', 'complejidad', 'plazo', 'requisitos', 'dias_activos',
             'documentos_recibidos', 'expedientes_pendientes', 'observaciones')
RISK_LEVELS = ('Bajo', 'Moderado', 'Alto', 'Pendiente')
LOW_CONFIDENCE = 0.60
MODEL_DIR = ROOT / 'models'


@lru_cache(maxsize=1)
def metadata():
    return json.loads((MODEL_DIR / 'metadata.json').read_text(encoding='utf-8-sig'))


@lru_cache(maxsize=2)
def load_model(kind):
    files = {'modelo_riesgo': 'riesgo_administrativo.joblib', 'modelo_curriculos': 'analisis_curricular.joblib'}
    info = metadata()[kind]
    for line in (MODEL_DIR / 'requirements_ml.txt').read_text(encoding='utf-8-sig').splitlines():
        if not line.strip():
            continue
        package, expected = line.split('==')
        if version(package) != expected or metadata()['versiones'][package.replace('-', '_')] != expected:
            raise ValueError(f'La versión instalada de {package} no coincide con los metadatos.')
    if info['archivo'] != files[kind]:
        raise ValueError('El nombre del artefacto no coincide con los metadatos.')
    # Solo se deserializan los dos artefactos locales entregados con el proyecto.
    model = joblib.load(MODEL_DIR / files[kind])
    if not isinstance(model, Pipeline):
        raise ValueError('Se esperaba un Pipeline entrenado.')
    if kind == 'modelo_riesgo':
        transforms = [step for _, step in model.steps if isinstance(step, ColumnTransformer)]
        parts = [piece for _, piece, _ in transforms[0].transformers_] if transforms else []
        if (tuple(info['variables']) != VARIABLES or tuple(model.feature_names_in_) != VARIABLES or
                list(model.classes_) != info['clases'] or set(model.classes_) != {0, 1} or
                not isinstance(model.steps[-1][1], LogisticRegression) or
                not any(isinstance(part, OneHotEncoder) for part in parts) or
                not any(isinstance(part, StandardScaler) for part in parts)):
            raise ValueError('La firma del modelo administrativo no coincide.')
    elif (list(model.classes_) != info['categorias'] or
          not isinstance(model.steps[0][1], TfidfVectorizer) or
          not isinstance(model.steps[-1][1], MultinomialNB)):
        raise ValueError('La firma del modelo curricular no coincide.')
    return model


def risk(inputs):
    model = load_model('modelo_riesgo')
    matrix = pd.DataFrame([{name: inputs[name] for name in VARIABLES}], columns=list(VARIABLES))
    probability = float(model.predict_proba(matrix)[0, list(model.classes_).index(1)])
    level = 'Bajo' if probability < 0.35 else 'Moderado' if probability < 0.65 else 'Alto'
    return probability, level


def classify(fragments):
    if not fragments:
        return []
    model = load_model('modelo_curriculos')
    probabilities = model.predict_proba([fragment['text'] for fragment in fragments])
    return [
        {**fragment, 'category': str(model.classes_[index]), 'probability': float(row[index]),
         'low': bool(row[index] < LOW_CONFIDENCE)}
        for fragment, row, index in zip(fragments, probabilities, probabilities.argmax(axis=1), strict=True)
    ]


def model_warning(kind, error):
    current_app.logger.warning('Evaluación %s no disponible (%s).', kind, type(error).__name__)
