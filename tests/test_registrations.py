import csv
import http.client
import io
import json
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

from server import MAX_FILE_BYTES, ROOT, RegistrationError, RegistrationStore, make_handler, load_event

PNG = b'\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\rIDATx\x9cc`\x98\xd9\xf1\x1f\x00\x03\xdf\x02!a\xady\xca\x00\x00\x00\x00IEND\xaeB`\x82'


def fields(phone="3001234567", **kwargs):
    return {"name": "Andrés Rueda", "phone": phone, "slot": "09-10", "consent": "on", **kwargs}


def multipart(data, filename="pago.png", content=PNG):
    boundary = "HealthCodeTestBoundary"
    pieces = []
    for key, value in data.items():
        pieces.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{key}"\r\n\r\n{value}\r\n'.encode())
    pieces.append(f'--{boundary}\r\nContent-Disposition: form-data; name="receipt"; filename="{filename}"\r\nContent-Type: image/png\r\n\r\n'.encode() + content + b"\r\n")
    pieces.append(f"--{boundary}--\r\n".encode())
    return b"".join(pieces), f"multipart/form-data; boundary={boundary}"


class StoreTestCase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.config = {**load_event(), "date": "2099-12-20"}
        self.store = RegistrationStore(Path(self.temp.name) / "data", self.config)

    def count(self):
        with closing(self.store.connect()) as connection:
            return connection.execute("select count(*) from registrations").fetchone()[0]


class RegistrationTests(StoreTestCase):
    def test_data_and_receipt_survive_reopening(self):
        result = self.store.register(fields(), "pago.png", PNG)
        reopened = RegistrationStore(self.store.data_dir, self.config)
        with closing(reopened.connect()) as connection:
            record = connection.execute("select * from registrations").fetchone()
        self.assertEqual(record["code"], result["code"])
        self.assertEqual(record["phone"], "+573001234567")
        self.assertEqual(record["status"], "payment_pending_review")
        self.assertEqual(record["slot_id"], "09-10")
        self.assertEqual(result["slot"]["start"], "09:00")
        self.assertEqual((reopened.data_dir / record["receipt_path"]).read_bytes(), PNG)

    def test_same_phone_can_register_again_in_same_and_other_slots(self):
        first = self.store.register(fields(), "pago.png", PNG)
        second = self.store.register(fields("+57 300 123 4567", name="Otra persona"), "segundo.png", PNG)
        third = self.store.register(fields(slot="10-11"), "tercero.png", PNG)
        self.assertEqual(len({result["code"] for result in (first, second, third)}), 3)
        self.assertEqual(self.count(), 3)
        rows = self.store.admin_registrations()["registrations"]
        self.assertEqual({row["phone"] for row in rows}, {"+573001234567"})
        self.assertEqual({row["receipt_original_name"] for row in rows}, {"pago.png", "segundo.png", "tercero.png"})
        for row in rows:
            receipt, _, _ = self.store.receipt_for(row["id"])
            self.assertEqual(receipt.read_bytes(), PNG)
        self.assertEqual([slot["available"] for slot in self.store.public_event()["slots"]], [16, 17])

    def test_concurrent_registrations_with_same_phone_respect_capacity(self):
        self.config["slots"][0]["capacity"] = 1

        def register(_):
            try:
                self.store.register(fields(), "pago.png", PNG)
                return 201
            except RegistrationError as error:
                return error.status

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sorted(pool.map(register, range(2))), [201, 409])
        self.assertEqual(self.count(), 1)

    def test_same_phone_can_register_after_cancellation(self):
        self.store.register(fields(), "pago.png", PNG)
        row = self.store.admin_registrations()["registrations"][0]
        self.store.update_registration(row["id"], "cancelled")
        result = self.store.register(fields(), "nuevo.png", PNG)
        self.assertNotEqual(result["code"], row["code"])
        self.assertEqual(self.count(), 2)
        self.assertEqual(self.store.public_event()["slots"][0]["available"], 17)

    def test_capacity_is_enforced_atomically(self):
        self.config["slots"][0]["capacity"] = 1

        def register(phone):
            try:
                self.store.register(fields(phone), "pago.png", PNG)
                return 201
            except RegistrationError as error:
                return error.status

        with ThreadPoolExecutor(max_workers=2) as pool:
            statuses = list(pool.map(register, ["3001111111", "3002222222"]))
        self.assertEqual(sorted(statuses), [201, 409])
        self.assertEqual(self.count(), 1)
        event = self.store.public_event()
        self.assertEqual(event["slots"][0]["available"], 0)
        self.assertFalse(event["slots"][0]["open"])
        self.assertEqual(event["slots"][1]["available"], 18)
        self.assertTrue(event["registrations_open"])

    def test_each_class_has_its_own_capacity(self):
        self.config["slots"][0]["capacity"] = 1
        self.config["slots"][1]["capacity"] = 1
        self.store.register(fields(), "pago.png", PNG)
        event = self.store.public_event()
        self.assertEqual([slot["available"] for slot in event["slots"]], [0, 1])
        result = self.store.register(fields("3007654321", slot="10-11"), "pago.png", PNG)
        self.assertEqual(result["slot"]["start"], "10:00")
        self.assertEqual([slot["available"] for slot in result["event"]["slots"]], [0, 0])
        self.assertFalse(result["event"]["registrations_open"])

    def test_invalid_submissions_save_nothing(self):
        submissions = [
            (fields(consent=""), "pago.png", PNG),
            (fields(phone="123"), "pago.png", PNG),
            (fields(), "pago.png", b"archivo falso"),
            (fields(), "pago.html", PNG),
            (fields(), "pago.png", b""),
            (fields(website="spam"), "pago.png", PNG),
            (fields(slot=""), "pago.png", PNG),
            (fields(slot="11-12"), "pago.png", PNG),
        ]
        for data, filename, content in submissions:
            with self.subTest(filename=filename, data=data):
                with self.assertRaises(RegistrationError):
                    self.store.register(data, filename, content)
        self.assertEqual(self.count(), 0)
        self.assertEqual(list(self.store.receipts_dir.iterdir()), [])

    def test_oversized_receipt_is_rejected(self):
        with self.assertRaises(RegistrationError) as error:
            self.store.register(fields(), "pago.png", b"x" * (MAX_FILE_BYTES + 1))
        self.assertEqual(error.exception.status, 413)
        self.assertEqual(self.count(), 0)

    def test_real_png_can_be_attached(self):
        content = (ROOT / "public" / "assets" / "healthcode.png").read_bytes()
        result = self.store.register(fields(), "comprobante.png", content)
        self.assertEqual(result["status"], "payment_pending_review")
        self.assertEqual(next(self.store.receipts_dir.iterdir()).read_bytes(), content)

    def test_ended_event_is_closed(self):
        self.config["date"] = "2000-01-01"
        with self.assertRaises(RegistrationError) as error:
            self.store.register(fields(), "pago.png", PNG)
        self.assertEqual(error.exception.status, 410)
        self.assertEqual(self.count(), 0)

    def test_price_and_payment_status_are_assigned_by_the_server(self):
        self.store.register(fields(price="1", status="paid"), "pago.png", PNG)
        with closing(self.store.connect()) as connection:
            row = connection.execute("select price, status from registrations").fetchone()
        self.assertEqual(row["price"], 10000)
        self.assertEqual(row["status"], "payment_pending_review")

    def test_export_contains_receipt_reference_and_neutralizes_formulas(self):
        self.store.register(fields(name="=Andrés Rueda"), "../pago.png", PNG)
        destination = Path(self.temp.name) / "exports" / "inscripciones.csv"
        self.assertEqual(self.store.export_csv(destination), 1)
        with destination.open(encoding="utf-8-sig", newline="") as file:
            row = next(csv.DictReader(file))
        self.assertEqual(row["nombre"], "'=Andrés Rueda")
        self.assertEqual(row["archivo_original"], "pago.png")
        self.assertTrue((self.store.data_dir / row["comprobante"]).is_file())
        self.assertEqual(row["horario"], "09-10")

    def test_previous_registrations_are_preserved_without_guessing_their_class(self):
        directory = Path(self.temp.name) / "previous-version"
        directory.mkdir()
        (directory / "receipts").mkdir()
        receipt = directory / "receipts" / "original.png"
        receipt.write_bytes(PNG)
        with sqlite3.connect(directory / "registrations.sqlite3") as connection:
            connection.execute("""create table registrations (
                id text primary key, code text not null unique, event_date text not null,
                name text not null, phone text not null, price integer not null,
                currency text not null, status text not null default 'payment_pending_review',
                receipt_path text not null, receipt_original_name text not null,
                receipt_mime text not null, created_at text not null, consent_at text not null,
                unique(event_date, phone))""")
            connection.execute("insert into registrations values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                ("old-id", "KB-ORIGINAL", self.config["date"], "Persona anterior", "+573000000000", 25000, "COP", "payment_pending_review", "receipts/original.png", "original.png", "image/png", "2026-12-11", "2026-12-11"))
        reopened = RegistrationStore(directory, self.config)
        with closing(reopened.connect()) as connection:
            row = connection.execute("select * from registrations").fetchone()
        self.assertEqual(row["code"], "KB-ORIGINAL")
        self.assertIsNone(row["slot_id"])
        self.assertEqual(receipt.read_bytes(), PNG)
        self.assertEqual([slot["available"] for slot in reopened.public_event()["slots"]], [18, 18])
        reopened.register(fields("3000000000"), "nuevo.png", PNG)
        reopened = RegistrationStore(directory, self.config)
        reopened.register(fields("3000000000"), "tercero.png", PNG)
        self.assertEqual(len(reopened.admin_registrations()["registrations"]), 3)
        self.assertEqual(receipt.read_bytes(), PNG)


class HttpTests(StoreTestCase):
    def request(self, path, method="GET", body=None, headers=None):
        # Exercise the real HTTP parser and handler without binding a TCP port.
        body = body or b""
        headers = {"Host": "healthcode.test", "Content-Length": str(len(body)), **(headers or {})}
        request = f"{method} {path} HTTP/1.0\r\n" + "".join(f"{key}: {value}\r\n" for key, value in headers.items()) + "\r\n"

        class Connection:
            def __init__(self, content):
                self.input = io.BytesIO(content)
                self.output = bytearray()

            def makefile(self, *args):
                return self.input

            def sendall(self, content):
                self.output.extend(content)

            def settimeout(self, timeout):
                pass

        connection = Connection(request.encode() + body)
        handler = getattr(self, "handler", None) or make_handler(self.store, admin_auth=getattr(self, "admin_auth", None))
        handler(connection, ("127.0.0.1", 0), object())
        response = http.client.HTTPResponse(Connection(bytes(connection.output)))
        response.begin()
        return response.status, response.read(), dict(response.getheaders())

    def test_multipart_api_saves_the_receipt(self):
        body, content_type = multipart(fields())
        status, response, _ = self.request("/api/registrations", "POST", body, {"Content-Type": content_type})
        self.assertEqual(status, 201)
        self.assertRegex(json.loads(response)["code"], r"^KB-[0-9A-F]{10}$")
        self.assertEqual(self.count(), 1)

    def test_native_form_works_without_javascript(self):
        body, content_type = multipart(fields())
        status, response, headers = self.request("/inscripciones", "POST", body, {"Content-Type": content_type})
        self.assertEqual(status, 201)
        self.assertTrue(headers["Content-Type"].startswith("text/html"))
        self.assertIn(b"KB-", response)
        self.assertIn("09:00–10:00", response.decode())
        self.assertEqual(self.count(), 1)

    def test_http_form_accepts_repeated_phone(self):
        codes = set()
        for name in ["Primera persona", "Segunda persona"]:
            body, content_type = multipart(fields(name=name))
            status, response, _ = self.request("/api/registrations", "POST", body, {"Content-Type": content_type})
            self.assertEqual(status, 201)
            codes.add(json.loads(response)["code"])
        self.assertEqual(len(codes), 2)
        self.assertEqual(self.count(), 2)

    def test_private_files_and_registration_list_are_not_public(self):
        self.store.register(fields(), "pago.png", PNG)
        receipt_name = next(self.store.receipts_dir.iterdir()).name
        paths = ["/data/registrations.sqlite3", "/data/receipts/" + receipt_name, "/api/registrations", "/.git/config", "/event.json", "/exports/inscripciones.csv", "/src/../data/registrations.sqlite3", "/src/%2e%2e/data/registrations.sqlite3"]
        for path in paths:
            with self.subTest(path=path):
                self.assertEqual(self.request(path)[0], 404)

    def test_public_event_does_not_include_personal_data(self):
        self.store.register(fields(), "pago.png", PNG)
        status, response, _ = self.request("/api/event")
        self.assertEqual(status, 200)
        self.assertNotIn(b"3001234567", response)
        self.assertNotIn("Andrés", response.decode())
        for key in ("receipt_path", "receipt_original_name", "receipt_content", "registrations", "name", "phone"):
            self.assertNotIn(key, json.loads(response))

    def test_cross_origin_submission_is_rejected(self):
        body, content_type = multipart(fields())
        status, _, _ = self.request("/api/registrations", "POST", body, {"Content-Type": content_type, "Origin": "https://otro-sitio.example"})
        self.assertEqual(status, 403)
        self.assertEqual(self.count(), 0)

    def test_page_and_frontend_assets_are_available(self):
        for path in ["/", "/src/styles.css", "/src/main.js", "/public/assets/kettlebell-winter.svg", "/public/assets/healthcode.png"]:
            with self.subTest(path=path):
                status, response, _ = self.request(path)
                self.assertEqual(status, 200)
                self.assertTrue(response)

    def test_homepage_contains_real_counts_without_javascript(self):
        self.store.register(fields(), "pago.png", PNG)
        status, response, _ = self.request("/")
        page = response.decode()
        self.assertEqual(status, 200)
        self.assertIn("17 de 18 cupos disponibles", page)
        self.assertIn("18 de 18 cupos disponibles", page)
        self.assertNotIn("Consultando cupos", page)
        self.assertIn('name="slot" value="09-10" required>', page)

    def test_stale_full_class_is_rejected_before_saving_a_receipt(self):
        self.config["slots"][0]["capacity"] = 1
        self.store.register(fields(), "pago.png", PNG)
        body, content_type = multipart(fields("3007654321"))
        status, response, _ = self.request("/api/registrations", "POST", body, {"Content-Type": content_type})
        self.assertEqual(status, 409)
        self.assertIn("slot", json.loads(response)["fields"])
        self.assertEqual(self.count(), 1)
        self.assertEqual(len(list(self.store.receipts_dir.iterdir())), 1)


if __name__ == "__main__":
    unittest.main()
