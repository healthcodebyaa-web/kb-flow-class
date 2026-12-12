#!/usr/bin/env python3
"""Kettlebell Flow: página pública e inscripciones con comprobantes privados."""

import argparse
import csv
import html
import json
import mimetypes
import os
import re
import sqlite3
import uuid
import webbrowser
import getpass
from contextlib import closing
from datetime import date, datetime
from email import policy
from email.parser import BytesParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, unquote
from zoneinfo import ZoneInfo

from admin_auth import AdminAuth, bootstrap_admin, save_password
from server_errors import RegistrationError
from receipts import MAX_FILE_BYTES, validate_png

ROOT = Path(__file__).resolve().parent
MAX_BODY_BYTES = MAX_FILE_BYTES + 64 * 1024


def load_event(path=ROOT / "event.json"):
    config = json.loads(Path(path).read_text(encoding="utf-8"))
    date.fromisoformat(config["date"])
    ZoneInfo(config["timezone"])
    slots = config.get("slots")
    if not isinstance(slots, list) or not slots:
        raise ValueError("Define al menos un horario en slots.")
    ids = set()
    for slot in slots:
        if not re.fullmatch(r"[a-z0-9-]{1,40}", slot["id"]) or slot["id"] in ids:
            raise ValueError("Cada horario necesita un id único.")
        ids.add(slot["id"])
        for key in ("start", "end"):
            if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", slot[key]):
                raise ValueError("Las horas deben tener formato HH:MM.")
        if slot["end"] <= slot["start"]:
            raise ValueError("La hora final debe ser posterior al inicio.")
        if type(slot["capacity"]) is not int or slot["capacity"] < 1:
            raise ValueError("Cada horario debe tener una capacidad positiva.")
    if type(config["price"]) is not int or config["price"] < 0:
        raise ValueError("price debe ser un entero no negativo.")
    return config


def normalize_fields(fields):
    errors = {}
    name = " ".join(str(fields.get("name", "")).split())
    if not 2 <= len(name) <= 100 or not any(char.isalpha() for char in name):
        errors["name"] = "Escribe tu nombre completo, entre 2 y 100 caracteres."
    raw_phone = str(fields.get("phone", "")).strip()
    digits = re.sub(r"[^0-9]", "", raw_phone)
    if not re.fullmatch(r"\+?[0-9 ()-]+", raw_phone):
        errors["phone"] = "Escribe un celular válido."
    elif not raw_phone.startswith("+"):
        if len(digits) == 10 and digits.startswith("3"):
            digits = "57" + digits
        elif not (len(digits) == 12 and digits.startswith("573")):
            errors["phone"] = "Usa 10 dígitos para Colombia o incluye + y el código de tu país."
    if not 8 <= len(digits) <= 15 or digits.startswith("0"):
        errors["phone"] = "Escribe un celular válido con su código de país."
    consent = fields.get("consent") in (True, "on", "true")
    if not consent:
        errors["consent"] = "Necesitamos tu autorización para gestionar la inscripción."
    if fields.get("website"):
        raise RegistrationError("No pudimos procesar el formulario.")
    if errors:
        raise RegistrationError("Revisa los campos señalados.", fields=errors)
    return {"name": name, "phone": "+" + digits}


def validate_receipt(filename, content, max_file_bytes=MAX_FILE_BYTES):
    return validate_png(filename, content, max_file_bytes)


class RegistrationStore:
    max_receipt_bytes = MAX_FILE_BYTES

    def __init__(self, data_dir, config):
        self.config = config
        self.data_dir = Path(data_dir).resolve()
        self.receipts_dir = self.data_dir / "receipts"
        self.receipts_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.db_path = self.data_dir / "registrations.sqlite3"
        with closing(self.connect()) as connection:
            connection.execute("pragma journal_mode=wal")
            connection.execute("begin immediate")
            table_sql = """
                create table if not exists registrations (
                    id text primary key,
                    code text not null unique,
                    event_date text not null,
                    slot_id text,
                    name text not null,
                    phone text not null,
                    price integer not null,
                    currency text not null,
                    status text not null default 'payment_pending_review',
                    receipt_path text not null,
                    receipt_original_name text not null,
                    receipt_mime text not null,
                    created_at text not null,
                    consent_at text not null,
                    updated_at text
                )
            """
            connection.execute(table_sql)
            columns = {row["name"] for row in connection.execute("pragma table_info(registrations)")}
            if "slot_id" not in columns:
                connection.execute("alter table registrations add column slot_id text")
            if "updated_at" not in columns:
                connection.execute("alter table registrations add column updated_at text")
            self._remove_phone_uniqueness(connection, table_sql)
            connection.execute("create index if not exists registrations_by_slot on registrations(event_date, slot_id)")
            connection.commit()
        self.db_path.chmod(0o600)

    @staticmethod
    def _remove_phone_uniqueness(connection, table_sql):
        # SQLite requires an atomic rebuild to remove a table-level constraint.
        indexes = connection.execute("select name from pragma_index_list('registrations') where \"unique\" = 1").fetchall()
        has_phone_limit = any(
            [row["name"] for row in connection.execute("select name from pragma_index_info(?)", (index["name"],))]
            == ["event_date", "phone"] for index in indexes
        )
        if not has_phone_limit:
            return
        schema_objects = connection.execute("select sql from sqlite_master where tbl_name = 'registrations' and type in ('index', 'trigger') and sql is not null").fetchall()
        connection.execute(table_sql.replace("registrations (", "registrations_phone_migration (", 1))
        connection.execute("""insert into registrations_phone_migration
            select id, code, event_date, slot_id, name, phone, price, currency, status,
                receipt_path, receipt_original_name, receipt_mime, created_at, consent_at, updated_at
            from registrations""")
        connection.execute("drop table registrations")
        connection.execute("alter table registrations_phone_migration rename to registrations")
        for item in schema_objects:
            connection.execute(item["sql"])

    def connect(self):
        connection = sqlite3.connect(self.db_path, timeout=10)
        connection.row_factory = sqlite3.Row
        return connection

    def slot_has_started(self, slot):
        timezone = ZoneInfo(self.config["timezone"])
        start = datetime.fromisoformat(self.config["date"] + "T" + slot["start"]).replace(tzinfo=timezone)
        return datetime.now(timezone) >= start

    def public_event(self):
        with closing(self.connect()) as connection:
            counts = dict(connection.execute("select slot_id, count(*) from registrations where event_date = ? and status != 'cancelled' group by slot_id", (self.config["date"],)).fetchall())
        slots = []
        for slot in self.config["slots"]:
            available = max(0, slot["capacity"] - counts.get(slot["id"], 0))
            slots.append({**slot, "available": available, "open": available > 0 and not self.slot_has_started(slot)})
        return {**self.config, "slots": slots, "registrations_open": any(slot["open"] for slot in slots), "max_receipt_bytes": self.max_receipt_bytes}

    def register(self, fields, filename, content):
        person = normalize_fields(fields)
        slot = next((slot for slot in self.config["slots"] if slot["id"] == fields.get("slot")), None)
        if slot is None:
            raise RegistrationError("Elige la clase de las 9:00 o de las 10:00.", fields={"slot": "Selecciona uno de los horarios disponibles."})
        original_name, extension, mime = validate_receipt(filename, content)
        if self.slot_has_started(slot):
            raise RegistrationError("Las inscripciones para este encuentro ya están cerradas.", status=410)
        registration_id = uuid.uuid4().hex
        code = "KB-" + registration_id[:10].upper()
        timestamp = datetime.now(ZoneInfo("UTC")).isoformat()
        receipt_name = registration_id + extension
        receipt_path = self.receipts_dir / receipt_name
        connection = self.connect()
        receipt_created = False
        try:
            connection.execute("begin immediate")
            count = connection.execute("select count(*) from registrations where event_date = ? and slot_id = ? and status != 'cancelled'", (self.config["date"], slot["id"])).fetchone()[0]
            if count >= slot["capacity"]:
                raise RegistrationError("Esta clase se llenó. Puedes elegir el otro horario si todavía tiene cupos.", status=409, fields={"slot": "Se completaron los cupos de este horario."})
            with receipt_path.open("xb") as receipt_file:
                receipt_created = True
                receipt_path.chmod(0o600)
                receipt_file.write(content)
                receipt_file.flush()
                os.fsync(receipt_file.fileno())
            connection.execute("""
                insert into registrations
                (id, code, event_date, slot_id, name, phone, price, currency, receipt_path,
                 receipt_original_name, receipt_mime, created_at, consent_at)
                values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (registration_id, code, self.config["date"], slot["id"], person["name"], person["phone"], self.config["price"], self.config["currency"], "receipts/" + receipt_name, original_name, mime, timestamp, timestamp))
            connection.commit()
        except Exception:
            connection.rollback()
            if receipt_created:
                receipt_path.unlink(missing_ok=True)
            raise
        finally:
            connection.close()
        return {"code": code, "status": "payment_pending_review", "slot": {"id": slot["id"], "start": slot["start"], "end": slot["end"]}, "event": self.public_event()}

    def admin_registrations(self):
        with closing(self.connect()) as connection:
            rows = connection.execute("""select id, code, event_date, slot_id, name, phone, price, currency,
                status, receipt_original_name, receipt_mime, created_at, updated_at from registrations
                where event_date = ? order by created_at desc, id""", (self.config["date"],)).fetchall()
        return {"registrations": [dict(row) for row in rows], "event": self.public_event()}

    def update_registration(self, registration_id, status, slot_id=None):
        if status not in ("payment_pending_review", "confirmed", "cancelled"):
            raise RegistrationError("Selecciona un estado válido.")
        with closing(self.connect()) as connection:
            try:
                connection.execute("begin immediate")
                row = connection.execute("select * from registrations where id = ? and event_date = ?",
                                         (registration_id, self.config["date"])).fetchone()
                if row is None:
                    raise RegistrationError("No encontramos esta inscripción.", status=404)
                target_slot = slot_id if slot_id is not None else row["slot_id"]
                if status != "cancelled":
                    slot = next((item for item in self.config["slots"] if item["id"] == target_slot), None)
                    if slot is None:
                        raise RegistrationError("Asigna un horario para reservar el cupo.")
                    needs_seat = row["status"] == "cancelled" or row["slot_id"] != target_slot
                    if needs_seat:
                        if self.slot_has_started(slot):
                            raise RegistrationError("Este horario ya comenzó. No se pueden reservar nuevos cupos.", status=409)
                        count = connection.execute("""select count(*) from registrations
                            where event_date = ? and slot_id = ? and status != 'cancelled' and id != ?""",
                            (self.config["date"], target_slot, registration_id)).fetchone()[0]
                        if count >= slot["capacity"]:
                            raise RegistrationError("Este horario está completo. Selecciona otro para reservar el cupo.", status=409)
                else:
                    target_slot = row["slot_id"]
                connection.execute("update registrations set status = ?, slot_id = ?, updated_at = ? where id = ?",
                                   (status, target_slot, datetime.now(ZoneInfo("UTC")).isoformat(), registration_id))
                connection.commit()
            except Exception:
                connection.rollback()
                raise
        return self.admin_registrations()

    def receipt_for(self, registration_id):
        with closing(self.connect()) as connection:
            row = connection.execute("select code, receipt_path, receipt_mime from registrations where id = ? and event_date = ?",
                                     (registration_id, self.config["date"])).fetchone()
        if row is None:
            raise RegistrationError("Comprobante no encontrado.", status=404)
        path = (self.data_dir / row["receipt_path"]).resolve()
        if not path.is_relative_to(self.receipts_dir) or not path.is_file():
            raise RegistrationError("Comprobante no encontrado.", status=404)
        return path, row["receipt_mime"], row["code"]

    def export_csv(self, destination):
        destination = Path(destination)
        destination.parent.mkdir(parents=True, exist_ok=True)
        with closing(self.connect()) as connection:
            rows = connection.execute("select code, event_date, slot_id, name, phone, price, currency, status, receipt_path, receipt_original_name, created_at from registrations order by created_at").fetchall()
        columns = ["inscripcion", "fecha_evento", "horario", "nombre", "celular", "valor", "moneda", "estado", "comprobante", "archivo_original", "fecha_inscripcion"]
        with destination.open("w", encoding="utf-8-sig", newline="") as output:
            destination.chmod(0o600)
            writer = csv.writer(output)
            writer.writerow(columns)
            for row in rows:
                writer.writerow(["'" + value if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")) else value for value in row])
        return len(rows)


def parse_multipart(content_type, body):
    if not content_type.lower().startswith("multipart/form-data;"):
        raise RegistrationError("Envía el formulario con su comprobante adjunto.", status=415)
    message = BytesParser(policy=policy.default).parsebytes(("Content-Type: " + content_type + "\r\nMIME-Version: 1.0\r\n\r\n").encode("ascii") + body)
    if not message.is_multipart() or message.defects:
        raise RegistrationError("No pudimos leer el archivo adjunto. Vuelve a seleccionarlo.")
    fields, upload = {}, None
    for part in message.iter_parts():
        if part.is_multipart() or part.get_content_disposition() != "form-data":
            raise RegistrationError("El formato del formulario no es válido.")
        key = part.get_param("name", header="content-disposition")
        if part.get_filename() is not None and key != "receipt":
            raise RegistrationError("Adjunta un solo pantallazo PNG en el campo del comprobante.")
        content = part.get_payload(decode=True) or b""
        if key == "receipt":
            if upload is not None:
                raise RegistrationError("Adjunta un solo comprobante.")
            upload = (part.get_filename() or "", content)
        elif key in ("name", "phone", "slot", "consent", "website"):
            if key in fields or len(content) > 2048:
                raise RegistrationError("El formato del formulario no es válido.")
            try:
                fields[key] = content.decode("utf-8")
            except UnicodeDecodeError:
                raise RegistrationError("No pudimos leer uno de los campos.") from None
    return fields, upload or ("", b"")


def render_slot_options(event):
    options = []
    for index, slot in enumerate(event["slots"], 1):
        slot_id = html.escape(slot["id"], quote=True)
        start = html.escape(slot["start"].lstrip("0"))
        end = html.escape(slot["end"].lstrip("0"))
        disabled = "" if slot["open"] else " disabled"
        if slot["open"]:
            availability = f'{slot["available"]} de {slot["capacity"]} cupos disponibles'
        else:
            availability = "Clase completa" if slot["available"] == 0 else "Inscripciones cerradas"
        options.append(
            f'<label class="slot"><input id="slot-{slot_id}" type="radio" name="slot" value="{slot_id}" required{disabled}>'
            f'<span class="slot-box"><span class="slot-top">CLASE {index:02d}</span>'
            f'<strong class="slot-time">{start} <small>a. m.</small></strong>'
            f'<span class="slot-range">hasta las {end} a. m.</span>'
            f'<span class="slot-availability" data-slot-count>{availability}</span>'
            f'<meter class="slot-meter" min="0" max="{slot["capacity"]}" value="{slot["available"]}" aria-hidden="true"></meter></span></label>'
        )
    return "\n".join(options)


def make_handler(store, root=ROOT, admin_auth=None):
    root = Path(root).resolve()
    admin_auth = admin_auth or AdminAuth(store.data_dir / "admin-auth.json")

    class Handler(BaseHTTPRequestHandler):
        server_version = "HealthCode"

        def respond(self, status, payload, content_type="application/json; charset=utf-8", head=False, headers=None):
            if isinstance(payload, (dict, list)):
                payload = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            elif isinstance(payload, str):
                payload = payload.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "strict-origin-when-cross-origin")
            self.send_header("Content-Security-Policy", "default-src 'self'; img-src 'self'; style-src 'self'; script-src 'self'; font-src 'self'; connect-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'; object-src 'none'")
            for name, value in (headers or {}).items():
                self.send_header(name, value)
            self.end_headers()
            if not head:
                self.wfile.write(payload)

        def do_HEAD(self):
            self.safe_get(head=True)

        def do_GET(self):
            self.safe_get()

        def safe_get(self, head=False):
            try:
                self.serve_get(head=head)
            except RegistrationError as error:
                self.respond(error.status, {"error": str(error)}, head=head)
            except (OSError, sqlite3.Error, ValueError):
                self.respond(503, {"error": "No pudimos consultar el sitio. Inténtalo de nuevo."}, head=head)

        def serve_get(self, head=False):
            path = unquote(urlparse(self.path).path)
            if path in ("/admin", "/admin/"):
                return self.respond(200, (root / "admin.html").read_text(encoding="utf-8"), "text/html; charset=utf-8", head=head,
                                    headers={"X-Robots-Tag": "noindex, nofollow"})
            if path.startswith(("/api/admin/", "/admin/receipts/")):
                try:
                    session = admin_auth.require(self.headers)
                    if path == "/api/admin/session":
                        return self.respond(200, {"csrf": session["csrf"]}, head=head)
                    if path == "/api/admin/registrations":
                        return self.respond(200, store.admin_registrations(), head=head)
                    match = re.fullmatch(r"/admin/receipts/([a-zA-Z0-9-]{1,64})", path)
                    if match:
                        receipt, mime, code = store.receipt_for(match[1])
                        return self.respond(200, receipt.read_bytes(), mime, head=head,
                            headers={"Content-Disposition": f'inline; filename="{code}{receipt.suffix}"',
                                     "X-Robots-Tag": "noindex, nofollow"})
                    return self.respond(404, {"error": "No encontrado."}, head=head)
                except RegistrationError as error:
                    return self.respond(error.status, {"error": str(error)}, head=head)
                except (OSError, ValueError, sqlite3.Error):
                    return self.respond(500, {"error": "No pudimos consultar el panel. Inténtalo de nuevo."}, head=head)
            if path == "/api/event":
                return self.respond(200, store.public_event(), head=head)
            if path == "/healthz":
                return self.respond(200, {"ok": True}, head=head)
            if path in ("/", "/index.html"):
                target = root / "index.html"
                page = target.read_text(encoding="utf-8")
                page = page.replace("Máx. 3 MB", f"Máx. {store.max_receipt_bytes // (1024 * 1024)} MB")
                page = re.sub(r"<!-- slots:start -->.*?<!-- slots:end -->", lambda match: render_slot_options(store.public_event()), page, flags=re.DOTALL)
                return self.respond(200, page, "text/html; charset=utf-8", head=head)
            elif path.startswith(("/src/", "/public/")):
                target = (root / path.lstrip("/")).resolve()
                allowed_roots = (root / "src", root / "public")
                if not any(target.is_relative_to(folder) for folder in allowed_roots) or any(part.startswith(".") for part in Path(path).parts):
                    return self.respond(404, {"error": "No encontrado."}, head=head)
                if target.suffix.lower() not in (".css", ".js", ".svg", ".png", ".jpg", ".jpeg", ".webp", ".woff2", ".txt"):
                    return self.respond(404, {"error": "No encontrado."}, head=head)
            else:
                return self.respond(404, {"error": "No encontrado."}, head=head)
            if not target.is_file():
                return self.respond(404, {"error": "No encontrado."}, head=head)
            content_type = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
            if target.suffix == ".js":
                content_type = "text/javascript; charset=utf-8"
            return self.respond(200, target.read_bytes(), content_type, head=head)

        def do_POST(self):
            path = urlparse(self.path).path
            if path.startswith("/api/admin/"):
                return self.admin_post(path)
            if path not in ("/api/registrations", "/inscripciones"):
                return self.respond(404, {"error": "No encontrado."})
            native_form = path == "/inscripciones"
            try:
                origin = self.headers.get("Origin")
                if origin and urlparse(origin).netloc.lower() != self.headers.get("Host", "").lower():
                    raise RegistrationError("Envía la inscripción desde la página de HealthCode.", status=403)
                if self.headers.get("Transfer-Encoding"):
                    raise RegistrationError("El formato de envío no es compatible.", status=400)
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                except ValueError:
                    raise RegistrationError("El tamaño del envío no es válido.") from None
                if length <= 0 or length > store.max_receipt_bytes + 64 * 1024:
                    max_mb = store.max_receipt_bytes // (1024 * 1024)
                    raise RegistrationError(f"El comprobante debe pesar como máximo {max_mb} MB.", status=413)
                self.connection.settimeout(60)
                body = self.rfile.read(length)
                if len(body) != length:
                    raise RegistrationError("El archivo no se recibió completo. Inténtalo de nuevo.")
                fields, (filename, content) = parse_multipart(self.headers.get("Content-Type", ""), body)
                result = store.register(fields, filename, content)
                if native_form:
                    return self.respond(201, self.confirmation_page(result=result), "text/html; charset=utf-8")
                return self.respond(201, result)
            except RegistrationError as error:
                if native_form:
                    return self.respond(error.status, self.confirmation_page(error=str(error)), "text/html; charset=utf-8")
                return self.respond(error.status, {"error": str(error), "fields": error.fields})
            except (OSError, sqlite3.Error, ValueError):
                if native_form:
                    return self.respond(500, self.confirmation_page(error="No pudimos guardar la inscripción. Inténtalo de nuevo en unos momentos."), "text/html; charset=utf-8")
                return self.respond(500, {"error": "No pudimos guardar la inscripción. Inténtalo de nuevo en unos momentos."})

        def admin_post(self, path):
            try:
                origin = urlparse(self.headers.get("Origin", ""))
                if origin.scheme not in ("http", "https") or origin.netloc.lower() != self.headers.get("Host", "").lower():
                    raise RegistrationError("Abre el panel desde la página de HealthCode.", status=403)
                if path != "/api/admin/login":
                    admin_auth.require(self.headers, mutation=True)
                if self.headers.get("Transfer-Encoding"):
                    raise RegistrationError("El formato de envío no es compatible.")
                if self.headers.get("Content-Type", "").split(";")[0] != "application/json":
                    raise RegistrationError("El formato de envío no es compatible.", status=415)
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                except ValueError:
                    raise RegistrationError("El tamaño del envío no es válido.") from None
                if not 0 < length <= 4096:
                    raise RegistrationError("El envío supera el tamaño permitido.", status=413)
                self.connection.settimeout(15)
                body = self.rfile.read(length)
                try:
                    data = json.loads(body)
                except (ValueError, UnicodeDecodeError):
                    raise RegistrationError("No pudimos leer los datos enviados.") from None
                if len(body) != length or not isinstance(data, dict):
                    raise RegistrationError("El formato de envío no es válido.")
                if path == "/api/admin/login":
                    token, session = admin_auth.login(data.get("password"), self.client_address[0])
                    admin_auth.logout(self.headers)
                    return self.respond(200, {"csrf": session["csrf"]}, headers={"Set-Cookie": admin_auth.cookie(token)})
                if path == "/api/admin/logout":
                    admin_auth.logout(self.headers)
                    return self.respond(200, {"ok": True}, headers={"Set-Cookie": admin_auth.cookie(clear=True)})
                if path == "/api/admin/password":
                    admin_auth.change_password(self.headers, data.get("current_password"), data.get("new_password"))
                    return self.respond(200, {"ok": True}, headers={"Set-Cookie": admin_auth.cookie(clear=True)})
                match = re.fullmatch(r"/api/admin/registrations/([a-zA-Z0-9-]{1,64})/update", path)
                if match:
                    return self.respond(200, store.update_registration(match[1], data.get("status"), data.get("slot_id")))
                return self.respond(404, {"error": "No encontrado."})
            except RegistrationError as error:
                return self.respond(error.status, {"error": str(error)})
            except (OSError, ValueError, TypeError, sqlite3.Error):
                return self.respond(500, {"error": "No pudimos completar la acción. Inténtalo de nuevo."})

        @staticmethod
        def confirmation_page(result=None, error=None):
            if error:
                content = '<h1>Revisa tu inscripción.</h1><p>' + html.escape(error) + '</p><a class="button" href="/\u0023inscripcion">Volver al formulario ↗</a>'
            else:
                slot_label = html.escape(result["slot"]["start"] + "–" + result["slot"]["end"])
                content = '<h1>¡Recibimos tu inscripción!</h1><p class="success-slot">Clase de ' + slot_label + '</p><p>Guardamos tus datos y el comprobante. El equipo de HealthCode revisará el pago y te contactará para confirmar tu cupo.</p><div class="confirmation-code"><span>Tu número de inscripción</span><strong>' + html.escape(result["code"]) + '</strong></div><a class="button" href="/">Volver al inicio ↗</a>'
            return '<!doctype html><html lang="es"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>Inscripción · HealthCode</title><link rel="stylesheet" href="/src/styles.css"><body><main class="container section"><p class="eyebrow">Kettlebell Flow · HealthCode</p><section class="success-panel">' + content + '</section></main></body></html>'

    return Handler


def create_server(host, port, store, root=ROOT, admin_auth=None):
    return ThreadingHTTPServer((host, port), make_handler(store, root, admin_auth))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default=os.environ.get("HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("PORT", "4173")))
    parser.add_argument("--data-dir", type=Path, default=Path(os.environ.get("DATA_DIR", str(ROOT / "data"))))
    parser.add_argument("--export", type=Path, help="Exporta las inscripciones a CSV y termina.")
    parser.add_argument("--open-browser", action="store_true", help="Abre la página en el navegador al iniciar.")
    parser.add_argument("--set-admin-password", action="store_true", help="Establece o restablece tu contraseña privada.")
    args = parser.parse_args()
    store = RegistrationStore(args.data_dir, load_event())
    if args.export:
        count = store.export_csv(args.export)
        print(f"Exportadas {count} inscripciones a {args.export}")
        return
    if args.set_admin_password:
        password = getpass.getpass("Nueva contraseña privada (mín. 12 caracteres): ")
        if password != getpass.getpass("Repite la contraseña: "):
            parser.error("Las contraseñas no coinciden.")
        try:
            save_password(store.data_dir / "admin-auth.json", password)
        except ValueError as error:
            parser.error(str(error))
        (store.data_dir / "admin-access.txt").unlink(missing_ok=True)
        print("Contraseña actualizada. Abre /admin e inicia sesión.")
        return
    auth_path = bootstrap_admin(store.data_dir)
    secure_cookie = os.environ.get("ADMIN_COOKIE_SECURE", "0" if args.host in ("127.0.0.1", "localhost", "::1") else "1") == "1"
    server = create_server(args.host, args.port, store, admin_auth=AdminAuth(auth_path, secure_cookie))
    print(f"HealthCode · Kettlebell Flow: http://{args.host}:{server.server_port}", flush=True)
    print(f"Panel privado: /admin · Acceso inicial en {store.data_dir / 'admin-access.txt'} (si no has cambiado la contraseña).", flush=True)
    if args.open_browser:
        browser_host = "127.0.0.1" if args.host == "0.0.0.0" else args.host
        webbrowser.open(f"http://{browser_host}:{server.server_port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
