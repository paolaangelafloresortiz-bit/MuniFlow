import re
import unicodedata
from dataclasses import dataclass

from pypdf import PdfReader

MIN_DOCUMENT_LETTERS = 120
MAX_PAGES = 25
MAX_TEXT = 24_000
MAX_FRAGMENTS = 120
LOW_SHARE = 0.65

SECTION_TERMS = {
    'Perfil y contacto': ('perfil profesional', 'perfil personal', 'perfil', 'objetivo profesional',
                          'datos de contacto', 'contacto'),
    'Formación': ('formacion academica', 'formacion', 'educacion', 'estudios superiores', 'estudios'),
    'Experiencia': ('experiencia profesional', 'experiencia laboral', 'experiencia', 'practicas preprofesionales'),
    'Habilidades': ('habilidades tecnicas', 'habilidades', 'competencias tecnicas', 'competencias'),
    'Cursos y certificaciones': ('cursos y certificaciones', 'cursos', 'certificaciones', 'capacitaciones'),
}

CONTENT_TERMS = {
    'Perfil y contacto': ('perfil profesional', 'objetivo profesional', 'datos de contacto'),
    'Formación': ('formacion academica', 'estudios superiores', 'grado academico', 'titulo profesional'),
    'Experiencia': ('experiencia laboral', 'experiencia profesional', 'practicas preprofesionales'),
    'Habilidades': ('habilidades tecnicas', 'competencias tecnicas', 'manejo de', 'dominio de'),
    'Cursos y certificaciones': ('curso de', 'cursos de', 'certificacion', 'capacitacion'),
}

CV_TITLES = {'curriculum vitae', 'curriculo vitae', 'curriculum', 'curriculo', 'hoja de vida', 'cv'}
ACADEMIC_HEADINGS = {
    'resumen', 'abstract', 'introduccion', 'marco teorico', 'metodologia', 'planteamiento del problema',
    'resultados', 'discusion', 'conclusiones', 'referencias', 'referencias bibliograficas', 'bibliografia',
}

TERM_PATTERNS = {
    section: re.compile(r'\b(?:' + '|'.join(map(re.escape, terms)) + r')\b')
    for section, terms in CONTENT_TERMS.items()
}


@dataclass
class ExtractedCurriculum:
    text: str
    fragments: list
    partial: bool = False


def extract_curriculum(path):
    pages, fragments = [], []
    with path.open('rb') as stream:
        reader = PdfReader(stream, strict=True)
        if reader.is_encrypted:
            return ExtractedCurriculum('', [])
        remaining = MAX_TEXT
        partial = len(reader.pages) > MAX_PAGES
        for index, page in enumerate(reader.pages[:MAX_PAGES], start=1):
            text = page.extract_text() or ''
            partial |= len(text) > remaining
            sample = text[:remaining]
            pages.append(sample)
            for line in sample.splitlines():
                line = line.strip()
                if len(line) >= 10 and sum(character.isalpha() for character in line) >= 5:
                    fragments.append({'page': index, 'text': line})
                if len(fragments) == MAX_FRAGMENTS:
                    break
            remaining -= len(sample)
            if not remaining or len(fragments) == MAX_FRAGMENTS:
                partial = True
                break
    return ExtractedCurriculum('\n'.join(pages), fragments, partial)


def normalize(text):
    decomposed = unicodedata.normalize('NFKD', text.casefold())
    return ''.join(char for char in decomposed if not unicodedata.combining(char))


def headings(text):
    for line in text.splitlines():
        line = re.sub(r'^\s*(?:\d+(?:\.\d+)*[.)]?|[ivx]+[.)])\s+', '', normalize(line))
        # Reconoce encabezados solos y etiquetas seguidas de dos puntos.
        yield ' '.join(line.split(':', 1)[0].strip(' \t.-–—').split())


def review_document(extracted, classified, categories):
    groups = {category: [] for category in categories}
    for fragment in classified:
        groups.setdefault(fragment['category'], []).append(fragment)
    count = len(classified)
    low = sum(bool(item['low']) for item in classified)
    share = low / count if count else None
    if extracted is None:
        return dict(state='Texto no disponible para revisión', show_warning=True, groups=groups,
                    total=count, low=low, share=share, characters=None, recognizable=None,
                    sections=(), academic_count=None, partial=False)

    text = extracted.text
    titles = set(headings(text))
    sections = [label for label, terms in SECTION_TERMS.items() if titles.intersection(terms)]
    academic_count = len(titles & ACADEMIC_HEADINGS)
    recognized_sections = set(sections)
    recognizable = 0
    for fragment in extracted.fragments:
        matches = {section for section, pattern in TERM_PATTERNS.items() if pattern.search(normalize(fragment['text']))}
        recognizable += bool(matches)
        recognized_sections.update(matches)

    title_found = bool(titles & CV_TITLES)
    strong_structure = title_found and len(sections) >= 2
    indications = len(recognized_sections) >= 2 and (
        title_found or len(sections) >= 2 or (len(recognized_sections) >= 3 and recognizable >= 3)
    )
    academic_structure = academic_count >= 2 and not strong_structure
    uncertain_predictions = share is not None and share >= LOW_SHARE
    weak_structure = not title_found and len(sections) < 2 and len(recognized_sections) < 4

    letters = sum(char.isalpha() for char in text)
    show_warning = True
    if not text.strip():
        state = 'Sin texto extraíble'
    elif letters < MIN_DOCUMENT_LETTERS or len(extracted.fragments) < 3:
        state = 'Texto insuficiente'
    elif academic_structure or not indications or (uncertain_predictions and weak_structure):
        state = 'Pertinencia no concluyente'
    else:
        state = 'Se observan indicios curriculares'
        show_warning = False
    return dict(state=state, show_warning=show_warning, groups=groups, total=count, low=low, share=share,
                characters=len(text.strip()), recognizable=recognizable, sections=sections,
                academic_count=academic_count, partial=extracted.partial)
