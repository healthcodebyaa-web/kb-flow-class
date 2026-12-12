"""Lazy cloud services; keep the platform's vercel_runtime package unshadowed."""
import os
import sqlite3
import threading

from server_errors import RegistrationError

_lock = threading.Lock()
_services = None


def get_services():
    global _services
    if _services is not None:
        return _services
    with _lock:
        if _services is not None:
            return _services
        try:
            url = os.environ.get('DATABASE_URL', '')
            password_hash = os.environ.get('ADMIN_PASSWORD_HASH', '')
            if not url or not password_hash:
                raise ValueError('Missing deployment configuration')
            from postgres_store import Database, PostgresRegistrationStore
            from postgres_auth import PostgresAdminAuth
            from server import load_event
            database = Database(url)
            database.initialize(password_hash)
            _services = (PostgresRegistrationStore(database, load_event()), PostgresAdminAuth(database))
        except (ValueError, sqlite3.Error):
            raise RegistrationError('El sitio está en configuración. Inténtalo de nuevo en unos momentos.', status=503) from None
    return _services


class StoreProxy:
    def __getattr__(self, name):
        return getattr(get_services()[0], name)


class AuthProxy:
    def __getattr__(self, name):
        return getattr(get_services()[1], name)
