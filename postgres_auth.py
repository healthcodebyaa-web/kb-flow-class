"""Owner authentication shared by all Vercel instances through PostgreSQL."""
import hashlib
import hmac
import json
import secrets
import uuid
from contextlib import closing

from admin_auth import AdminAuth, SESSION_SECONDS, password_record
from server_errors import RegistrationError

AUTH_LOCK = 80420261222


def verify(password, record):
    if not isinstance(password, str) or len(password) > 256:
        return False
    digest = hashlib.scrypt(password.encode(), salt=bytes.fromhex(record['salt']),
                            n=32768, r=8, p=1, maxmem=64 * 1024 * 1024)
    return hmac.compare_digest(digest.hex(), record['digest'])


def token_hash(token):
    return hashlib.sha256(token.encode()).hexdigest()


class PostgresAdminAuth(AdminAuth):
    def __init__(self, database):
        self.database = database
        self.secure_cookies = True

    def login(self, password, address):
        failure = None
        result = None
        # All replicas use the same lock, attempts and credential version.
        with closing(self.database.connect()) as connection:
            try:
                connection.execute('begin')
                connection.execute('select pg_advisory_xact_lock(?)', (AUTH_LOCK,))
                connection.execute("delete from admin_attempts where attempted_at < now() - interval '15 minutes'")
                counts = connection.execute('''select count(*) as total,
                    count(*) filter (where address = ?) as per_address from admin_attempts''', (address,)).fetchone()
                if counts['per_address'] >= 5 or counts['total'] >= 50:
                    failure = RegistrationError('Demasiados intentos. Espera 15 minutos e inténtalo de nuevo.', status=429)
                else:
                    row = connection.execute('select * from admin_identity where id = 1 for update').fetchone()
                    if row is None:
                        failure = RegistrationError('El acceso privado aún no está configurado.', status=503)
                    elif not verify(password, json.loads(row['password_record'])):
                        connection.execute('insert into admin_attempts(address) values (?)', (address,))
                        failure = RegistrationError('Contraseña incorrecta.', status=401)
                    else:
                        connection.execute('delete from admin_attempts where address = ?', (address,))
                        connection.execute('delete from admin_sessions where expires_at <= now()')
                        token = secrets.token_urlsafe(32)
                        csrf = secrets.token_urlsafe(32)
                        connection.execute('''insert into admin_sessions(token_hash, csrf, version, expires_at)
                            values (?, ?, ?, now() + ? * interval '1 second')''',
                            (token_hash(token), csrf, row['version'], SESSION_SECONDS))
                        result = (token, {'csrf': csrf})
                connection.commit()
            except Exception:
                connection.rollback()
                raise
        if failure:
            raise failure
        return result

    def require(self, headers, mutation=False):
        with closing(self.database.connect()) as connection:
            row = connection.execute('''select s.csrf from admin_sessions s
                join admin_identity a on a.id = 1 and a.version = s.version
                where s.token_hash = ? and s.expires_at > now()''', (token_hash(self.token(headers)),)).fetchone()
        if row is None:
            raise RegistrationError('Inicia sesión para acceder al panel privado.', status=401)
        if mutation and not hmac.compare_digest(headers.get('X-CSRF-Token', ''), row['csrf']):
            raise RegistrationError('La sesión no permite esta acción. Recarga el panel.', status=403)
        return {'csrf': row['csrf']}

    def logout(self, headers):
        with closing(self.database.connect()) as connection:
            connection.execute('delete from admin_sessions where token_hash = ?', (token_hash(self.token(headers)),))
            connection.commit()

    def change_password(self, headers, current, new):
        self.require(headers, mutation=True)
        try:
            if not isinstance(new, str):
                raise ValueError('Escribe una contraseña válida.')
            new_record = password_record(new)
        except ValueError as error:
            raise RegistrationError(str(error)) from None
        with closing(self.database.connect()) as connection:
            try:
                connection.execute('begin')
                connection.execute('select pg_advisory_xact_lock(?)', (AUTH_LOCK,))
                # Re-check inside the transaction, including logout/password rotation races.
                row = connection.execute('''select a.* from admin_identity a join admin_sessions s
                    on s.version = a.version where a.id = 1 and s.token_hash = ?
                    and s.expires_at > now() and s.csrf = ? for update of a''',
                    (token_hash(self.token(headers)), headers.get('X-CSRF-Token', ''))).fetchone()
                if row is None:
                    raise RegistrationError('Inicia sesión de nuevo para cambiar la contraseña.', status=401)
                if not verify(current, json.loads(row['password_record'])):
                    raise RegistrationError('La contraseña actual es incorrecta.')
                connection.execute('update admin_identity set password_record = ?, version = ? where id = 1',
                                   (json.dumps(new_record), uuid.uuid4().hex))
                connection.execute('delete from admin_sessions')
                connection.commit()
            except Exception:
                connection.rollback()
                raise
