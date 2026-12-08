# MuniFlow

Prototipo académico de gestión documental, trámites municipales y organización curricular para el caso de la Municipalidad Provincial de Yau. Paola Angela Flores Ortiz, Ingeniería de Software con Inteligencia Artificial, SENATI.

## Instalación y uso

Desde PowerShell en la carpeta del proyecto, ejecuta `.\INSTALAR.bat`. Usa el entorno virtual existente de Python 3.12, instala las dependencias, genera `.env` con una clave aleatoria si falta e inicializa SQLite y el catálogo original. Si solo necesitas inicializar SQLite, ejecuta el primer comando del bloque.

```powershell
.\.venv\Scripts\python.exe -m flask --app run init-db
.\.venv\Scripts\python.exe -m flask --app run create-admin
.\.venv\Scripts\python.exe -m flask --app run seed-demo
.\INICIAR.bat
```

Abre **http://127.0.0.1:8001**. Waitress escucha en la interfaz local y revisa los vencimientos cada 30 segundos. **http://127.0.0.1:8001/health** comprueba SQLite. La creación del administrador y la generación de datos ficticios solicitan la contraseña sin mostrarla. La generación puede repetirse sin duplicar registros.

### Correo privado y sesiones

Completa `MAILJET_API_KEY`, `MAILJET_SECRET_KEY` y `MAILJET_FROM_EMAIL` en `.env`. La dirección remitente debe estar validada en Mailjet. `MAILJET_FROM_NAME` es opcional. Conserva la clave `MUNIFLOW_SECRET_KEY` generada. La sesión caduca tras 15 minutos de inactividad. `SESSION_WARNING_SECONDS` ajusta el aviso antes de caducar. El acceso requiere contraseña y código entregado por el proveedor. [Documentación de Mailjet](https://dev.mailjet.com/docs/email-api/send-api-v31/send-basic-email)

Las cuentas ficticias tienen direcciones `example.test`. Vincula una dirección que puedas usar para la demostración. Reemplaza `correo-autorizado@example.com` antes de ejecutar el comando.

```powershell
.\.venv\Scripts\python.exe -m flask --app run change-demo-email ciudadano1 correo-autorizado@example.com
.\.venv\Scripts\python.exe -m flask --app run reevaluate-cases
.\.venv\Scripts\python.exe -m pip check
.\.venv\Scripts\python.exe -m pytest
```

Para la verificación automatizada se utiliza correo simulado y SQLite temporal. La base local, .env y los archivos privados se excluyen de Git.

## Estructura y tecnologías

- `app/` contiene la fábrica Flask, rutas por módulo, modelos Flask-SQLAlchemy, sesión Flask-Login, validaciones Flask-WTF, plantillas Jinja, CSS y JavaScript.
- `instance/` contiene SQLite y archivos privados. PyPDF valida y extrae texto, Pillow procesa fotografías y ReportLab genera reportes.
- `datasets/`, `models/`, `evaluation/` y `notebooks/` conservan los recursos originales. Joblib, Pandas, NumPy, SciPy y scikit-learn ejecutan las inferencias. Las versiones exactas proceden de `models/requirements_ml.txt`.
- `tests/` contiene pruebas de integración con pytest. `run.py` arranca Waitress localmente.

## Modelos y alcance

La regresión logística estima el riesgo de retraso con nueve variables, codificación de categorías y estandarización. El tablero utiliza umbrales operativos de 35 % y 65 % para mostrar riesgo bajo, moderado o alto. Se guardan las entradas, la fecha y el resultado. Las estimaciones orientan la atención y las decisiones sobre expedientes corresponden al personal.

TF-IDF representa fragmentos de texto y Naive Bayes los clasifica por tema documental. Los revisores consultan el fragmento original, su página y su probabilidad, y comprueban de forma independiente los requisitos objetivos. El análisis considera hasta 25 páginas, 24 000 caracteres y 120 fragmentos. PDF escaneados, cifrados o con poco texto requieren revisión manual.

Los modelos se entrenaron con datos sintéticos y requieren validación para uso institucional. Los plazos son referencias simuladas y el DNI se comprueba por formato y unicidad. La definición documental del catálogo solo aporta cantidades, por lo que los requisitos de los trámites se muestran numerados.
