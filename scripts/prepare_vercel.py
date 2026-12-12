"""Prepare a private env file without printing secrets or changing the owner's password."""
import getpass
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from admin_auth import password_record


def main():
    directory = ROOT / 'data'
    directory.mkdir(exist_ok=True)
    destination = directory / 'vercel.env'
    if destination.exists():
        print(f'El archivo privado ya existe: {destination}. Se conservaron sus valores.')
        return
    source = directory / 'admin-auth.json'
    if source.is_file():
        record = json.loads(source.read_text())
    else:
        password = getpass.getpass('Contraseña del panel (mínimo 12 caracteres): ')
        if password != getpass.getpass('Repite la contraseña: '):
            raise SystemExit('Las contraseñas no coinciden.')
        record = password_record(password)
    # Re-running must not overwrite an edited connection string.
    fd = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'w') as output:
        output.write('# Copia cada valor en Vercel > Settings > Environment Variables.\n')
        output.write('DATABASE_URL=REEMPLAZA_CON_LA_CONEXION_POSTGRESQL\n')
        output.write('ADMIN_PASSWORD_HASH=' + json.dumps(record, separators=(',', ':')) + '\n')
    print(f'Archivo privado preparado: {destination}. No lo subas a Git.')


if __name__ == '__main__':
    main()
