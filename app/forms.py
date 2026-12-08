import unicodedata

from email_validator import EmailNotValidError, validate_email
from flask_wtf import FlaskForm
from wtforms import EmailField, PasswordField, StringField
from wtforms.i18n import get_translations
from wtforms.validators import DataRequired, Length, Optional, Regexp, ValidationError


def strip(value):
    return value.strip() if value else value


def normalize(value):
    return value.strip().casefold() if value else value


def email_address(_, field):
    try:
        field.data = validate_email(field.data, check_deliverability=False).normalized.casefold()
    except EmailNotValidError:
        raise ValidationError('Ingresa una dirección de correo válida.') from None


def person_name(_, field):
    def letter(character):
        return unicodedata.category(character)[0] in ('L', 'M')

    if not any(character.isalpha() for character in field.data) or not all(
        letter(character) or character in " -'’" for character in field.data
    ):
        raise ValidationError('Usa letras, espacios, guiones o apóstrofos.')


class SpanishForm(FlaskForm):
    class Meta:
        def get_translations(self, form):
            return get_translations(['es'])


class LoginForm(SpanishForm):
    email = EmailField('Correo', filters=[normalize], validators=[DataRequired(), Length(max=254), email_address])
    password = PasswordField('Contraseña', validators=[DataRequired(), Length(min=12, max=128)])


class ProfileForm(SpanishForm):
    names = StringField('Nombres', filters=[strip], validators=[DataRequired(), Length(2, 60), person_name])
    surnames = StringField('Apellidos', filters=[strip], validators=[DataRequired(), Length(2, 80), person_name])
    username = StringField('Nombre de usuario', filters=[normalize], validators=[DataRequired(), Length(4, 30),
                           Regexp(r'[\w.-]{4,30}\Z', message='Usa letras, números, puntos, guiones o guiones bajos.')])
    phone = StringField('Celular', filters=[strip], validators=[Optional(), Regexp(r'9[0-9]{8}\Z', message='Usa nueve dígitos, comenzando por 9.')])


class IdentityForm(ProfileForm):
    dni = StringField('DNI', filters=[strip], validators=[DataRequired(), Regexp(r'[0-9]{8}\Z', message='Usa ocho dígitos.')])
    email = EmailField('Correo', filters=[normalize], validators=[DataRequired(), Length(max=254), email_address])


class RegistrationForm(IdentityForm):
    password = PasswordField('Contraseña', validators=[DataRequired(), Length(12, 128)])


class PasswordForm(SpanishForm):
    current = PasswordField('Contraseña actual', validators=[DataRequired(), Length(12, 128)])
    password = PasswordField('Nueva contraseña', validators=[DataRequired(), Length(12, 128)])
