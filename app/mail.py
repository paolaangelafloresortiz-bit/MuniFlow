import base64
import json
from http.client import HTTPException
from urllib.request import HTTPRedirectHandler, Request, build_opener

from flask import current_app, render_template

SUBJECT = 'Tu acceso seguro a MuniFlow'
MAILJET_URL = 'https://api.mailjet.com/v3.1/send'


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def code_validity():
    seconds = current_app.config['OTP_EXPIRATION_SECONDS']
    return 'cinco minutos' if seconds == 300 else f'{seconds} segundos'


def mailjet_ready():
    config = current_app.config
    return (
        config['MAIL_PROVIDER'] == 'mailjet'
        and config['MAIL_MODE'] == 'real'
        and config['MAILJET_API_URL'] == MAILJET_URL
        and all(config[name] for name in ('MAILJET_API_KEY', 'MAILJET_SECRET_KEY', 'MAILJET_FROM_EMAIL'))
    )


def send_code(email, code):
    config = current_app.config
    html = render_template('email/otp.html', code=code, validity=code_validity())
    plain = render_template('email/otp.txt', code=code, validity=code_validity())
    if current_app.testing:
        sender = config.get('TEST_MAIL_SENDER')
        return bool(sender and sender(email, code, SUBJECT, plain, html))
    if not mailjet_ready():
        current_app.logger.warning('OTP no enviado: configuración de Mailjet incompleta o no válida.')
        return False
    key, secret, address = (config[name] for name in ('MAILJET_API_KEY', 'MAILJET_SECRET_KEY', 'MAILJET_FROM_EMAIL'))
    payload = {'Messages': [{
        'From': {'Email': address, 'Name': config['MAILJET_FROM_NAME']},
        'To': [{'Email': email}], 'Subject': SUBJECT, 'TextPart': plain, 'HTMLPart': html,
    }]}
    authorization = base64.b64encode(f'{key}:{secret}'.encode()).decode()
    call = Request(MAILJET_URL, json.dumps(payload).encode(), headers={
        'Authorization': f'Basic {authorization}', 'Content-Type': 'application/json',
    })
    try:
        with build_opener(NoRedirect()).open(call, timeout=config['MAIL_TIMEOUT_SECONDS']) as response:
            accepted = json.load(response)['Messages'][0]['Status'] == 'success'
            if accepted:
                current_app.logger.info('Mailjet aceptó el mensaje OTP.')
            else:
                current_app.logger.warning('Mailjet rechazó el mensaje OTP.')
            return accepted
    except (OSError, HTTPException, ValueError, KeyError, IndexError, TypeError) as error:
        status = getattr(error, 'code', None)
        current_app.logger.warning(
            'Mailjet no confirmó el envío OTP (tipo=%s, HTTP=%s).',
            type(error).__name__,
            status if isinstance(status, int) else 'sin respuesta'
        )
        return False
