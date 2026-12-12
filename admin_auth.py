"""Single-owner password authentication; secrets never enter public assets."""

import hashlib
import hmac
import json
import os
import secrets
import threading
import time
from http.cookies import SimpleCookie
from pathlib import Path

from server_errors import RegistrationError

COOKIE_NAME = "hc_admin"
SESSION_SECONDS = 8 * 60 * 60


def password_record(password):
    if not 12 <= len(password) <= 256:
        raise ValueError("Usa una contraseña de entre 12 y 256 caracteres.")
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=32768, r=8, p=1, maxmem=64 * 1024 * 1024)
    return {"salt": salt.hex(), "digest": digest.hex()}


def save_password(path, password):
    record = password_record(password)
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as output:
        json.dump(record, output)
    os.replace(temporary, path)
    path.chmod(0o600)


def bootstrap_admin(data_dir):
    """Generate a private first password once, without printing it or resetting it."""
    directory = Path(data_dir)
    auth_path = directory / "admin-auth.json"
    if not auth_path.exists():
        password = secrets.token_urlsafe(24)
        save_password(auth_path, password)
        access_path = directory / "admin-access.txt"
        fd = os.open(access_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as output:
            output.write("HealthCode · Acceso privado\nPágina: /admin\nContraseña: " + password + "\n\nCambia esta contraseña desde el panel al entrar.\n")
    return auth_path


class AdminAuth:
    def __init__(self, password_path, secure_cookies=True):
        self.path = Path(password_path)
        self.secure_cookies = secure_cookies
        self.sessions = {}
        self.attempts = {}
        self.lock = threading.RLock()

    def cookie(self, token="", clear=False):
        value = f"{COOKIE_NAME}={token}; Path=/; HttpOnly; SameSite=Strict; Max-Age={0 if clear else SESSION_SECONDS}"
        return value + ("; Secure" if self.secure_cookies else "")

    def token(self, headers):
        cookie = SimpleCookie()
        try:
            cookie.load(headers.get("Cookie", ""))
            return cookie[COOKIE_NAME].value if COOKIE_NAME in cookie else ""
        except Exception:
            return ""

    def login(self, password, address):
        now = time.monotonic()
        with self.lock:
            self.attempts = {key: values for key, values in self.attempts.items() if values[-1] > now - 900}
            recent = [stamp for stamp in self.attempts.get(address, []) if stamp > now - 900]
            if len(recent) >= 5 or sum(map(len, self.attempts.values())) >= 50:
                raise RegistrationError("Demasiados intentos. Espera 15 minutos e inténtalo de nuevo.", status=429)
            self.attempts[address] = recent + [now]
            if not self.path.is_file():
                raise RegistrationError("El acceso privado aún no está configurado.", status=503)
            if not isinstance(password, str) or len(password) > 256:
                raise RegistrationError("Contraseña incorrecta.", status=401)
            credential_version = self.path.read_bytes()
            record = json.loads(credential_version)
            digest = hashlib.scrypt(password.encode(), salt=bytes.fromhex(record["salt"]), n=32768, r=8, p=1, maxmem=64 * 1024 * 1024)
            if not hmac.compare_digest(digest.hex(), record["digest"]):
                raise RegistrationError("Contraseña incorrecta.", status=401)
            self.attempts.pop(address, None)
            self.sessions = {token: session for token, session in self.sessions.items() if session["expires"] > now}
            token = secrets.token_urlsafe(32)
            self.sessions[token] = {"csrf": secrets.token_urlsafe(32), "expires": now + SESSION_SECONDS,
                                    "version": credential_version}
            return token, self.sessions[token]

    def require(self, headers, mutation=False):
        with self.lock:
            token = self.token(headers)
            session = self.sessions.get(token)
            if (not session or session["expires"] <= time.monotonic() or not self.path.is_file()
                    or session["version"] != self.path.read_bytes()):
                self.sessions.pop(token, None)
                raise RegistrationError("Inicia sesión para acceder al panel privado.", status=401)
            if mutation and not hmac.compare_digest(headers.get("X-CSRF-Token", ""), session["csrf"]):
                raise RegistrationError("La sesión no permite esta acción. Recarga el panel.", status=403)
            return session

    def logout(self, headers):
        with self.lock:
            self.sessions.pop(self.token(headers), None)

    def change_password(self, headers, current, new):
        with self.lock:
            self.require(headers, mutation=True)
            record = json.loads(self.path.read_text())
            if not isinstance(current, str) or len(current) > 256:
                raise RegistrationError("La contraseña actual es incorrecta.", status=400)
            digest = hashlib.scrypt(current.encode(), salt=bytes.fromhex(record["salt"]), n=32768, r=8, p=1, maxmem=64 * 1024 * 1024)
            if not hmac.compare_digest(digest.hex(), record["digest"]):
                raise RegistrationError("La contraseña actual es incorrecta.", status=400)
            if not isinstance(new, str):
                raise RegistrationError("Escribe una contraseña válida.")
            try:
                save_password(self.path, new)
            except ValueError as error:
                raise RegistrationError(str(error)) from None
            self.sessions.clear()
            (self.path.parent / "admin-access.txt").unlink(missing_ok=True)
