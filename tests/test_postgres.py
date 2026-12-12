"""Run with TEST_POSTGRES_URL against a disposable, loopback-only healthcode_test DB."""
import json
import os
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from unittest.mock import patch

import test_admin as admin_tests
import test_registrations as base

try:
    import psycopg
    from psycopg import sql
    from psycopg.conninfo import make_conninfo, conninfo_to_dict
except ImportError:
    psycopg = None


@unittest.skipUnless(psycopg and os.environ.get('TEST_POSTGRES_URL'), 'PostgreSQL de prueba no configurado')
class PostgresTests(unittest.TestCase):
    request = base.HttpTests.request
    post = admin_tests.AdminHttpTests.post
    login = admin_tests.AdminHttpTests.login
    person = admin_tests.AdminStoreTests.person

    def setUp(self):
        from admin_auth import password_record
        from postgres_store import Database, PostgresRegistrationStore
        from postgres_auth import PostgresAdminAuth
        from server import load_event
        self.root_url = os.environ['TEST_POSTGRES_URL']
        parsed = conninfo_to_dict(self.root_url)
        if parsed.get('host') not in ('127.0.0.1', 'localhost') or parsed.get('dbname') != 'healthcode_test':
            self.fail('Las pruebas solo aceptan healthcode_test en loopback.')
        self.schema = 'kb_flow_test_' + uuid.uuid4().hex
        with psycopg.connect(self.root_url, autocommit=True) as connection:
            connection.execute(sql.SQL('create schema {}').format(sql.Identifier(self.schema)))
        self.addCleanup(self.drop_schema)
        self.url = make_conninfo(self.root_url, options='-c search_path=' + self.schema)
        self.database = Database(self.url, allow_local=True)
        self.initial_hash = json.dumps(password_record(admin_tests.TEST_PASSWORD))
        self.database.initialize(self.initial_hash)
        self.config = {**load_event(), 'date': '2099-12-20'}
        self.store = PostgresRegistrationStore(self.database, self.config)
        self.admin_auth = PostgresAdminAuth(self.database)

    def drop_schema(self):
        with psycopg.connect(self.root_url, autocommit=True) as connection:
            connection.execute(sql.SQL('drop schema {} cascade').format(sql.Identifier(self.schema)))

    def count(self):
        with closing(self.store.connect()) as connection:
            return connection.execute('select count(*) from registrations').fetchone()[0]

    test_capacity_is_enforced_atomically = base.RegistrationTests.test_capacity_is_enforced_atomically
    test_same_phone_can_register_again_in_same_and_other_slots = base.RegistrationTests.test_same_phone_can_register_again_in_same_and_other_slots
    test_concurrent_registrations_with_same_phone_respect_capacity = base.RegistrationTests.test_concurrent_registrations_with_same_phone_respect_capacity
    test_same_phone_can_register_after_cancellation = base.RegistrationTests.test_same_phone_can_register_after_cancellation
    test_http_form_accepts_repeated_phone = base.HttpTests.test_http_form_accepts_repeated_phone
    test_each_class_has_its_own_capacity = base.RegistrationTests.test_each_class_has_its_own_capacity
    test_deletion_releases_only_its_slot_and_can_be_restored = admin_tests.AdminStoreTests.test_deletion_releases_only_its_slot_and_can_be_restored
    test_full_slot_rejects_restore_without_losing_cancelled_record = admin_tests.AdminStoreTests.test_full_slot_rejects_restore_without_losing_cancelled_record
    test_move_changes_both_counts_and_rejects_full_slot = admin_tests.AdminStoreTests.test_move_changes_both_counts_and_rejects_full_slot
    test_concurrent_restores_cannot_overbook = admin_tests.AdminStoreTests.test_concurrent_restores_cannot_overbook
    test_assigning_legacy_record_respects_capacity_and_date = admin_tests.AdminStoreTests.test_assigning_legacy_record_respects_capacity_and_date
    test_restoring_ended_class_is_rejected = admin_tests.AdminStoreTests.test_restoring_ended_class_is_rejected

    def test_existing_phone_constraint_is_migrated_without_losing_registrations(self):
        self.store.register(base.fields(), 'original.png', base.PNG)
        original = self.store.admin_registrations()['registrations'][0]
        self.store.update_registration(original['id'], 'confirmed')
        with closing(self.database.connect()) as connection:
            connection.execute('alter table registrations add constraint registrations_event_date_phone_key unique (event_date, phone)')
            connection.commit()
        self.database.initialize(self.initial_hash)
        self.store.register(base.fields(), 'nuevo.png', base.PNG)
        self.database.initialize(self.initial_hash)
        self.assertEqual(self.count(), 2)
        rows = self.store.admin_registrations()['registrations']
        self.assertEqual(next(row['status'] for row in rows if row['id'] == original['id']), 'confirmed')
        self.assertEqual(self.store.receipt_for(original['id'])[0].read_bytes(), base.PNG)

    def test_receipt_and_status_survive_new_function_instances(self):
        from postgres_store import Database, PostgresRegistrationStore
        person = self.person()
        self.store.update_registration(person['id'], 'confirmed')
        another = PostgresRegistrationStore(Database(self.url, allow_local=True), self.config)
        self.assertEqual(another.admin_registrations()['registrations'][0]['status'], 'confirmed')
        self.assertEqual(another.receipt_for(person['id'])[0].read_bytes(), base.PNG)
        self.assertEqual(another.public_event()['slots'][0]['available'], 17)

    def test_only_png_three_mb_and_no_extra_record_on_failure(self):
        from receipts import MAX_FILE_BYTES
        from server import RegistrationError
        for filename, content in [('pago.pdf', b'%PDF-1.4\n%%EOF'), ('pago.png', b'\0' * (MAX_FILE_BYTES + 1)), ('pago.png', b'invalid')]:
            with self.assertRaises(RegistrationError): self.store.register(base.fields(), filename, content)
        self.assertEqual(self.count(), 0)
        self.assertEqual(self.store.public_event()['max_receipt_bytes'], MAX_FILE_BYTES)

    def test_login_and_receipt_work_across_replicas_and_logout_is_shared(self):
        from postgres_store import Database
        from postgres_auth import PostgresAdminAuth
        person = self.person()
        headers = self.login()
        self.admin_auth = PostgresAdminAuth(Database(self.url, allow_local=True))
        status, body, response_headers = self.request('/admin/receipts/' + person['id'], headers=headers)
        self.assertEqual((status, body), (200, base.PNG))
        self.assertEqual(response_headers['Content-Type'], 'image/png')
        self.assertEqual(self.post('/api/admin/logout', {}, headers)[0], 200)
        self.assertEqual(self.request('/admin/receipts/' + person['id'], headers=headers)[0], 401)

    def test_password_change_closes_all_replicas_and_redeploy_keeps_new_password(self):
        from postgres_store import Database
        from postgres_auth import PostgresAdminAuth
        one, two = self.login(), self.login()
        self.admin_auth = PostgresAdminAuth(Database(self.url, allow_local=True))
        status, _, _ = self.post('/api/admin/password', {'current_password': admin_tests.TEST_PASSWORD, 'new_password': 'new-cloud-owner-password'}, one)
        self.assertEqual(status, 200)
        self.database.initialize(self.initial_hash)
        for headers in [one, two]: self.assertEqual(self.request('/api/admin/session', headers=headers)[0], 401)
        self.assertEqual(self.post('/api/admin/login', {'password': admin_tests.TEST_PASSWORD})[0], 401)
        self.assertEqual(self.post('/api/admin/login', {'password': 'new-cloud-owner-password'})[0], 200)

    def test_failed_login_limits_are_shared_between_replicas(self):
        from postgres_auth import PostgresAdminAuth
        for _ in range(5):
            self.admin_auth = PostgresAdminAuth(self.database)
            self.assertEqual(self.post('/api/admin/login', {'password': 'wrong'})[0], 401)
        self.assertEqual(self.post('/api/admin/login', {'password': admin_tests.TEST_PASSWORD})[0], 429)

    def test_csrf_expiration_and_private_source_paths(self):
        headers = self.login()
        for path in ['/data/admin-auth.json', '/postgres_store.py', '/.env', '/requirements.txt']:
            self.assertEqual(self.request(path)[0], 404)
        self.assertEqual(self.post('/api/admin/logout', {}, {**headers, 'X-CSRF-Token': ''})[0], 403)
        with closing(self.database.connect()) as connection:
            connection.execute("update admin_sessions set expires_at = now() - interval '1 second'")
            connection.commit()
        self.assertEqual(self.request('/api/admin/session', headers=headers)[0], 401)

    def test_actual_vercel_entrypoint_uses_shared_backend(self):
        import api.index
        import cloud_runtime
        self.handler = api.index.handler
        with patch.object(cloud_runtime, '_services', (self.store, self.admin_auth)), patch.dict(os.environ, {'VERCEL': '1'}):
            self.assertEqual(self.request('/')[0], 200)
            headers = self.login()
            self.assertEqual(self.request('/api/admin/registrations', headers=headers)[0], 200)
            status, body, _ = self.request('/api/event')
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(body)['price'], 10000)

    def test_production_requires_tls_and_valid_initial_hash(self):
        from postgres_store import Database, validate_password_hash
        with self.assertRaises(ValueError): Database(self.root_url)
        for record in ['', '{}', '{"salt":"x","digest":"y"}', '[]']:
            with self.assertRaises(ValueError): validate_password_hash(record)
