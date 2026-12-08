from datetime import datetime
from io import BytesIO
from xml.sax.saxutils import escape

from flask import send_file
from reportlab.lib.colors import HexColor
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.platypus import Paragraph, SimpleDocTemplate

from . import LIMA


def date_label(timestamp):
    return datetime.fromtimestamp(timestamp, LIMA).strftime('%d/%m/%Y %H:%M')


def summary_pdf(filename, title, fields, sections):
    output = BytesIO()
    doc = SimpleDocTemplate(output, pagesize=A4, title=title, author='MuniFlow',
                            leftMargin=44, rightMargin=44, topMargin=40, bottomMargin=40)
    green = HexColor('#25463a')
    base = ParagraphStyle('Texto', fontSize=10.5, leading=15, spaceAfter=7)
    title_style = ParagraphStyle('Título', parent=base, fontSize=22, leading=27, textColor=green, spaceAfter=17)
    heading = ParagraphStyle('Sección', parent=base, fontName='Helvetica-Bold', textColor=green,
                             spaceBefore=12, keepWithNext=True)
    brand = ParagraphStyle('Marca', parent=base, fontName='Helvetica-Bold', textColor=green, spaceAfter=17)

    content = [Paragraph('MuniFlow · Municipalidad Provincial de Yau', brand), Paragraph(escape(title), title_style)]
    for label, value in fields:
        content.append(Paragraph(f'<b>{escape(label)}</b> · {escape(str(value))}', base))
    for label, values in sections:
        content.append(Paragraph(escape(label), heading))
        for value in values:
            content.append(Paragraph('<br/>'.join(escape(line) for line in value.splitlines()), base))

    doc.build(content)
    output.seek(0)
    return send_file(output, mimetype='application/pdf', as_attachment=True, download_name=filename)
