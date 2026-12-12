"""Check PostgreSQL, import local registrations, or reset the cloud owner's password."""
import argparse
import getpass
import json
import os
import sqlite3
import sys
import uuid
from contextlib import closing
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from admin_auth import password_record
from postgres_store import CLOUD_RECEIPT_BYTES, Database
from postgres_auth import AUTH_LOCK
from server import validate_receipt


def import_local(database, directory):
    directory = Path(directory).resolve()
    with closing(sqlite3.connect(f'{(directory / "registrations.sqlite3").as_uri()}?mode=ro', uri=True)) as source:
        source.row_factory = sqlite3.Row
        rows = source.execute('select * from registrations').fetchall()
    with closing(database.connect()) as target:
        try:
            target.execute('begin immediate')
            if target.execute('select count(*) from registrations').fetchone()[0]:
                raise ValueError('La base de destino ya tiene inscripciones. No se sobrescribieron datos.')
            for row in rows:
                receipt = (directory / row['receipt_path']).resolve()
                if not receipt.is_relative_to(directory / 'receipts'):
                    raise ValueError('Una ruta de comprobante está fuera de receipts/.')
                content = receipt.read_bytes()
                validate_receipt(row['receipt_original_name'], content, CLOUD_RECEIPT_BYTES)
                slot = row['slot_id'] if 'slot_id' in row.keys() else None
                updated = row['updated_at'] if 'updated_at' in row.keys() else None
                target.execute('''insert into registrations
                    (id, code, event_date, slot_id, name, phone, price, currency, status, receipt_path,
                     receipt_original_name, receipt_mime, receipt_content, created_at, consent_at, updated_at)
                    values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)''',
                    (row['id'], row['code'], row['event_date'], slot, row['name'], row['phone'], row['price'],
                     row['currency'], row['status'], row['receipt_path'], row['receipt_original_name'],
                     row['receipt_mime'], content, row['created_at'], row['consent_at'], updated))
            target.commit()
        except Exception:
            target.rollback()
            raise
    return len(rows)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--import-local', type=Path, metavar='DATA_DIR')
    parser.add_argument('--reset-password', action='store_true')
    args = parser.parse_args()
    url, initial_hash = os.environ.get('DATABASE_URL'), os.environ.get('ADMIN_PASSWORD_HASH')
    if not url or not initial_hash:
        parser.error('Configura DATABASE_URL y ADMIN_PASSWORD_HASH en el entorno de la terminal.')
    try:
        database = Database(url)
        database.initialize(initial_hash)
        if args.import_local:
            count = import_local(database, args.import_local)
            print(f'Importación completa: {count} inscripciones. La copia local permanece intacta.')
        elif args.reset_password:
            new = getpass.getpass('Nueva contraseña del panel publicado: ')
            if new != getpass.getpass('Repite la contraseña: '):
                parser.error('Las contraseñas no coinciden.')
            record = password_record(new)
            with closing(database.connect()) as connection:
                try:
                    connection.execute('begin')
                    connection.execute('select pg_advisory_xact_lock(?)', (AUTH_LOCK,))
                    connection.execute('update admin_identity set password_record = ?, version = ? where id = 1',
                                       (json.dumps(record), uuid.uuid4().hex))
                    connection.execute('delete from admin_sessions')
                    connection.commit()
                except Exception:
                    connection.rollback()
                    raise
            print('Contraseña publicada actualizada; sesiones anteriores cerradas.')
        else:
            with closing(database.connect()) as connection:
                connection.execute('select 1').fetchone()
            print('Conexión, esquema y acceso privado preparados para Vercel.')
    except (ValueError, sqlite3.Error, OSError) as error:
        parser.exit(1, f'No se completó la operación: {error}\n')


if __name__ == '__main__':
    main()
