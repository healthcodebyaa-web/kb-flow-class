"""Durable PostgreSQL storage for serverless deployments.

The small SQL adapter keeps the tested booking transactions shared with SQLite.
Receipts stay inside the same private database transaction as the registration.
"""
import json
import sqlite3
import uuid
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import psycopg
from psycopg.rows import dict_row

from server import RegistrationStore, normalize_fields, validate_receipt
from server_errors import RegistrationError

CLOUD_RECEIPT_BYTES = 3 * 1024 * 1024
BOOKING_LOCK = 80420261220
SCHEMA_LOCK = 80420261221


class Row:
    """sqlite3.Row-compatible mapping for the shared booking code."""
    def __init__(self, values):
        self.values = values

    def keys(self):
        return self.values.keys()

    def __getitem__(self, key):
        return list(self.values.values())[key] if isinstance(key, int) else self.values[key]

    def __iter__(self):
        return iter(self.values.values())


class Cursor:
    def __init__(self, cursor):
        self.cursor = cursor

    def fetchone(self):
        row = self.cursor.fetchone()
        return Row(row) if row is not None else None

    def fetchall(self):
        return [Row(row) for row in self.cursor.fetchall()]


class Connection:
    def __init__(self, url):
        try:
            self.raw = psycopg.connect(url, row_factory=dict_row, connect_timeout=8, prepare_threshold=None)
            # Transaction-local settings work with PgBouncer; startup options do not.
            self.raw.execute("set local statement_timeout = '12s'; set local lock_timeout = '8s'")
        except psycopg.Error:
            if getattr(self, 'raw', None) is not None:
                self.raw.close()
            raise sqlite3.OperationalError('No se pudo conectar al almacenamiento.') from None

    def execute(self, sql, params=None):
        try:
            if sql.lower().strip() == 'begin immediate':
                return Cursor(self.raw.execute('select pg_advisory_xact_lock(%s)', (BOOKING_LOCK,)))
            if sql.lower().strip() == 'begin':
                return None  # The constructor already started this transaction.
            return Cursor(self.raw.execute(sql.replace('?', '%s'), params))
        except psycopg.Error:
            # Preserve the HTTP handler's generic error response; never log a DSN.
            raise sqlite3.DatabaseError('No se pudo completar la operación de almacenamiento.') from None

    def commit(self):
        self.raw.commit()

    def rollback(self):
        self.raw.rollback()

    def close(self):
        try:
            self.raw.rollback()
        finally:
            self.raw.close()


class Database:
    def __init__(self, url, allow_local=False):
        # libpq performs the complete URI parse. Production must use TLS.
        from psycopg.conninfo import conninfo_to_dict
        try:
            settings = conninfo_to_dict(url)
        except psycopg.Error:
            raise ValueError('DATABASE_URL no es una conexión PostgreSQL válida.') from None
        if not allow_local and settings.get('sslmode') not in ('require', 'verify-ca', 'verify-full'):
            raise ValueError('DATABASE_URL debe exigir TLS con sslmode=require o verify-full.')
        self.url = url

    def connect(self):
        return Connection(self.url)

    def initialize(self, password_hash):
        record = validate_password_hash(password_hash)
        with closing(self.connect()) as connection:
            try:
                connection.execute('begin')
                connection.execute('select pg_advisory_xact_lock(?)', (SCHEMA_LOCK,))
                connection.execute('''create table if not exists registrations (
                    id text primary key, code text not null unique, event_date text not null,
                    slot_id text, name text not null, phone text not null, price integer not null,
                    currency text not null, status text not null default 'payment_pending_review',
                    receipt_path text not null, receipt_original_name text not null,
                    receipt_mime text not null, receipt_content bytea not null,
                    created_at text not null, consent_at text not null, updated_at text)''')
                # Existing deployments still have the old table-level constraint.
                connection.execute('alter table registrations drop constraint if exists registrations_event_date_phone_key')
                connection.execute('create index if not exists registrations_by_slot on registrations(event_date, slot_id)')
                connection.execute('''create table if not exists admin_identity (
                    id integer primary key check (id = 1), password_record text not null,
                    version text not null)''')
                connection.execute('''create table if not exists admin_sessions (
                    token_hash text primary key, csrf text not null, version text not null,
                    expires_at timestamptz not null)''')
                connection.execute('''create table if not exists admin_attempts (
                    id bigserial primary key, address text not null,
                    attempted_at timestamptz not null default now())''')
                connection.execute('create index if not exists admin_attempts_time on admin_attempts(attempted_at)')
                connection.execute('''insert into admin_identity(id, password_record, version)
                    values (1, ?, ?) on conflict (id) do nothing''',
                    (json.dumps(record), uuid.uuid4().hex))
                connection.commit()
            except Exception:
                connection.rollback()
                raise


def validate_password_hash(value):
    try:
        record = json.loads(value)
        if not isinstance(record, dict) or set(record) != {'salt', 'digest'}:
            raise ValueError()
        if len(bytes.fromhex(record['salt'])) != 16 or len(bytes.fromhex(record['digest'])) != 64:
            raise ValueError()
        return record
    except (TypeError, ValueError, KeyError):
        raise ValueError('ADMIN_PASSWORD_HASH debe ser el registro scrypt generado por prepare_vercel.py.') from None


@dataclass
class Receipt:
    content: bytes
    suffix: str

    def read_bytes(self):
        return self.content


class PostgresRegistrationStore(RegistrationStore):
    max_receipt_bytes = CLOUD_RECEIPT_BYTES

    def __init__(self, database, config):
        self.database = database
        self.config = config

    def connect(self):
        return self.database.connect()

    def register(self, fields, filename, content):
        person = normalize_fields(fields)
        original, extension, mime = validate_receipt(filename, content, self.max_receipt_bytes)
        slot = next((item for item in self.config['slots'] if item['id'] == fields.get('slot')), None)
        if slot is None:
            raise RegistrationError('Elige un horario disponible.', fields={'slot': 'Selecciona un horario.'})
        if self.slot_has_started(slot):
            raise RegistrationError('Las inscripciones para este horario ya están cerradas.', status=410)
        registration_id = uuid.uuid4().hex
        code = 'KB-' + registration_id[:10].upper()
        timestamp = datetime.now(ZoneInfo('UTC')).isoformat()
        with closing(self.connect()) as connection:
            try:
                connection.execute('begin immediate')
                count = connection.execute("select count(*) from registrations where event_date = ? and slot_id = ? and status != 'cancelled'",
                                           (self.config['date'], slot['id'])).fetchone()[0]
                if count >= slot['capacity']:
                    raise RegistrationError('Esta clase se llenó. Elige el otro horario si tiene cupos.', status=409,
                                            fields={'slot': 'Se completaron los cupos de este horario.'})
                connection.execute('''insert into registrations
                    (id, code, event_date, slot_id, name, phone, price, currency, receipt_path,
                     receipt_original_name, receipt_mime, receipt_content, created_at, consent_at)
                    values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)''',
                    (registration_id, code, self.config['date'], slot['id'], person['name'], person['phone'],
                     self.config['price'], self.config['currency'], 'receipts/' + registration_id + extension,
                     original, mime, content, timestamp, timestamp))
                connection.commit()
            except Exception:
                connection.rollback()
                raise
        return {'code': code, 'status': 'payment_pending_review', 'slot': slot, 'event': self.public_event()}

    def receipt_for(self, registration_id):
        with closing(self.connect()) as connection:
            row = connection.execute('''select code, receipt_mime, receipt_path, receipt_content
                from registrations where id = ? and event_date = ?''', (registration_id, self.config['date'])).fetchone()
        if row is None:
            raise RegistrationError('Comprobante no encontrado.', status=404)
        return Receipt(bytes(row['receipt_content']), Path(row['receipt_path']).suffix), row['receipt_mime'], row['code']
