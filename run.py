import errno
import logging
import os
import secrets
import socket
import sys
from pathlib import Path
from threading import Event, Thread

from app import create_app
from app.mail import mailjet_ready
from app.workflows import check_deadlines


def setup_env():
    root = Path(__file__).resolve().parent
    example = (root / '.env.example').read_text(encoding='utf-8')
    try:
        with (root / '.env').open('x', encoding='utf-8') as target:
            target.write(example.replace('MUNIFLOW_SECRET_KEY=\n', f'MUNIFLOW_SECRET_KEY={secrets.token_hex(32)}\n', 1))
    except FileExistsError:
        return


def monitor_deadlines(app, stop):
    while not stop.is_set():
        with app.app_context():
            try:
                check_deadlines()
            except Exception as error:
                app.logger.warning('Revisión de vencimientos no disponible (%s).', type(error).__name__)
        stop.wait(30)


app = create_app()


def bind_listener(listener, host, port):
    # En Windows, SO_REUSEADDR puede permitir que dos procesos escuchen en el mismo puerto.
    if hasattr(socket, 'SO_EXCLUSIVEADDRUSE'):
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
    listener.bind((host, port))


def run_server():
    from waitress import create_server

    host, port = '127.0.0.1', 8001
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        try:
            bind_listener(listener, host, port)
        except OSError as error:
            if error.errno == errno.EADDRINUSE or getattr(error, 'winerror', None) in (10013, 10048):
                print(f'No se pudo reservar el puerto {port}. Si MuniFlow ya está abierto, detén esa instancia '
                      'y vuelve a ejecutar INICIAR.bat para cargar el archivo .env actual.', file=sys.stderr)
                return 1
            raise
        server = create_server(app, sockets=[listener], threads=4, max_request_body_size=11 * 1024**2)
        logging.basicConfig(level=logging.INFO)
        with app.app_context():
            mail = 'configuración disponible' if mailjet_ready() else 'revisa la configuración en .env'
        print(f'MuniFlow en http://{host}:{port} (PID {os.getpid()}). Mailjet: {mail}.', flush=True)
        stop = Event()
        Thread(target=monitor_deadlines, args=(app, stop), daemon=True).start()
        try:
            server.run()
        finally:
            stop.set()
    return 0


if __name__ == '__main__':
    if sys.argv[1:] == ['--setup-env']:
        setup_env()
    elif sys.argv[1:]:
        raise SystemExit('Uso: python run.py [--setup-env]')
    else:
        raise SystemExit(run_server())
