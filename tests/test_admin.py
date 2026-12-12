import json
import time
from unittest.mock import patch
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

from admin_auth import AdminAuth, bootstrap_admin, save_password
from server import RegistrationError, RegistrationStore
import test_registrations as registration_tests
from test_registrations import StoreTestCase, PNG, fields

TEST_PASSWORD = 'test-only-owner-password-2026'


class AdminStoreTests(StoreTestCase):
    def person(self, phone='3001234567', **kwargs):
        self.store.register(fields(phone, **kwargs), 'pago.png', PNG)
        return next(row for row in self.store.admin_registrations()['registrations'] if row['phone'] == '+57' + phone)

    def test_confirmation_reserves_once_and_survives_restart(self):
        person = self.person()
        for _ in range(2):
            self.store.update_registration(person['id'], 'confirmed')
        reopened = RegistrationStore(self.store.data_dir, self.config)
        row = reopened.admin_registrations()['registrations'][0]
        self.assertEqual(row['status'], 'confirmed')
        self.assertTrue(row['updated_at'])
        self.assertEqual(reopened.public_event()['slots'][0]['available'], 17)

    def test_deletion_releases_only_its_slot_and_can_be_restored(self):
        person = self.person()
        self.person('3002222222', slot='10-11')
        self.store.update_registration(person['id'], 'cancelled')
        self.assertEqual([s['available'] for s in self.store.public_event()['slots']], [18, 17])
        self.assertEqual(self.store.receipt_for(person['id'])[0].read_bytes(), PNG)
        self.store.update_registration(person['id'], 'confirmed')
        self.assertEqual([s['available'] for s in self.store.public_event()['slots']], [17, 17])

    def test_full_slot_rejects_restore_without_losing_cancelled_record(self):
        self.config['slots'][0]['capacity'] = 1
        person = self.person()
        self.store.update_registration(person['id'], 'cancelled')
        self.person('3002222222')
        with self.assertRaises(RegistrationError) as error:
            self.store.update_registration(person['id'], 'confirmed')
        self.assertEqual(error.exception.status, 409)
        self.assertEqual(next(r for r in self.store.admin_registrations()['registrations'] if r['id'] == person['id'])['status'], 'cancelled')

    def test_move_changes_both_counts_and_rejects_full_slot(self):
        self.config['slots'][1]['capacity'] = 1
        person = self.person()
        self.person('3002222222', slot='10-11')
        with self.assertRaises(RegistrationError):
            self.store.update_registration(person['id'], 'confirmed', '10-11')
        self.assertEqual(self.store.public_event()['slots'][0]['available'], 17)
        other = next(p for p in self.store.admin_registrations()['registrations'] if p['id'] != person['id'])
        self.store.update_registration(other['id'], 'cancelled')
        self.store.update_registration(person['id'], 'confirmed', '10-11')
        self.assertEqual([s['available'] for s in self.store.public_event()['slots']], [18, 0])

    def test_concurrent_restores_cannot_overbook(self):
        self.config['slots'][0]['capacity'] = 1
        people = []
        for phone in ['3001111111', '3002222222']:
            person = self.person(phone)
            self.store.update_registration(person['id'], 'cancelled')
            people.append(person)
        def restore(person):
            try:
                self.store.update_registration(person['id'], 'confirmed')
                return 200
            except RegistrationError as error:
                return error.status
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sorted(pool.map(restore, people)), [200, 409])
        self.assertEqual(self.store.public_event()['slots'][0]['available'], 0)

    def test_assigning_legacy_record_respects_capacity_and_date(self):
        person = self.person()
        with closing(self.store.connect()) as connection:
            connection.execute('update registrations set slot_id = null where id = ?', (person['id'],))
            connection.commit()
        with self.assertRaises(RegistrationError):
            self.store.update_registration(person['id'], 'confirmed')
        self.store.update_registration(person['id'], 'confirmed', '10-11')
        self.assertEqual([s['available'] for s in self.store.public_event()['slots']], [18, 17])
        self.config['date'] = '2000-01-01'
        with self.assertRaises(RegistrationError) as error:
            self.store.update_registration(person['id'], 'cancelled')
        self.assertEqual(error.exception.status, 404)

    def test_restoring_ended_class_is_rejected(self):
        person = self.person()
        self.store.update_registration(person['id'], 'cancelled')
        self.store.slot_has_started = lambda slot: True
        with self.assertRaises(RegistrationError) as error:
            self.store.update_registration(person['id'], 'confirmed')
        self.assertEqual(error.exception.status, 409)

    def test_receipt_traversal_in_database_is_blocked(self):
        person = self.person()
        with closing(self.store.connect()) as connection:
            connection.execute('update registrations set receipt_path = ? where id = ?', ('../private.txt', person['id']))
            connection.commit()
        with self.assertRaises(RegistrationError) as error:
            self.store.receipt_for(person['id'])
        self.assertEqual(error.exception.status, 404)


class AdminHttpTests(StoreTestCase):
    request = registration_tests.HttpTests.request

    def setUp(self):
        super().setUp()
        self.auth_path = self.store.data_dir / 'admin-auth.json'
        save_password(self.auth_path, TEST_PASSWORD)
        self.admin_auth = AdminAuth(self.auth_path, secure_cookies=False)
        self.store.register(fields(), 'pago.png', PNG)
        self.person = self.store.admin_registrations()['registrations'][0]

    def post(self, path, data, headers=None):
        return self.request(path, 'POST', json.dumps(data).encode(), {
            'Content-Type': 'application/json', 'Origin': 'http://healthcode.test', **(headers or {})})

    def login(self):
        status, response, headers = self.post('/api/admin/login', {'password': TEST_PASSWORD})
        self.assertEqual(status, 200)
        self.assertIn('HttpOnly', headers['Set-Cookie'])
        self.assertIn('SameSite=Strict', headers['Set-Cookie'])
        return {'Cookie': headers['Set-Cookie'].split(';')[0], 'X-CSRF-Token': json.loads(response)['csrf']}

    def test_unauthenticated_private_data_and_receipts_are_blocked(self):
        for path in ['/api/admin/registrations', '/api/admin/session', '/admin/receipts/' + self.person['id']]:
            status, body, _ = self.request(path)
            self.assertEqual(status, 401)
            self.assertNotIn(self.person['name'], body.decode())
        for path in ['/data/admin-auth.json', '/data/admin-access.txt', '/admin.html', '/admin_auth.py']:
            self.assertEqual(self.request(path)[0], 404)
        status, body, headers = self.request('/admin')
        self.assertEqual(status, 200)
        self.assertNotIn(self.person['name'], body.decode())
        self.assertEqual(headers['Cache-Control'], 'no-store')

    def test_login_list_receipt_confirm_delete_and_public_counts(self):
        headers = self.login()
        status, body, _ = self.request('/api/admin/registrations', headers=headers)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)['registrations'][0]['phone'], '+573001234567')
        self.assertNotIn('receipt_path', json.loads(body)['registrations'][0])
        status, body, response_headers = self.request('/admin/receipts/' + self.person['id'], headers=headers)
        self.assertEqual(status, 200)
        self.assertEqual(body, PNG)
        self.assertEqual(response_headers['Content-Type'], 'image/png')
        self.assertEqual(response_headers['Cache-Control'], 'no-store')
        path = '/api/admin/registrations/' + self.person['id'] + '/update'
        for state, available in [('confirmed', 17), ('cancelled', 18)]:
            self.assertEqual(self.post(path, {'status': state}, headers)[0], 200)
            self.assertEqual(json.loads(self.request('/api/event')[1])['slots'][0]['available'], available)
        self.assertNotIn(self.person['name'], self.request('/api/event')[1].decode())

    def test_csrf_cross_origin_and_missing_origin_are_rejected(self):
        headers = self.login()
        path = '/api/admin/registrations/' + self.person['id'] + '/update'
        for bad in [{**headers, 'X-CSRF-Token': ''}, {**headers, 'Origin': 'https://evil.test'}, {**headers, 'Origin': ''}]:
            self.assertEqual(self.post(path, {'status': 'cancelled'}, bad)[0], 403)
        self.assertEqual(self.store.public_event()['slots'][0]['available'], 17)
        self.assertEqual(self.post('/api/admin/login', {'password': TEST_PASSWORD}, {'Origin': 'https://evil.test'})[0], 403)

    def test_wrong_password_rate_limit_and_forged_cookie(self):
        for _ in range(5):
            self.assertEqual(self.post('/api/admin/login', {'password': 'incorrect'})[0], 401)
        self.assertEqual(self.post('/api/admin/login', {'password': TEST_PASSWORD})[0], 429)
        self.assertEqual(self.request('/api/admin/registrations', headers={'Cookie': 'hc_admin=forged'})[0], 401)

    def test_logout_and_expiry_revoke_access_to_receipts(self):
        headers = self.login()
        self.assertEqual(self.post('/api/admin/logout', {}, headers)[0], 200)
        self.assertEqual(self.request('/admin/receipts/' + self.person['id'], headers=headers)[0], 401)
        headers = self.login()
        token = headers['Cookie'].split('=', 1)[1]
        self.admin_auth.sessions[token]['expires'] = time.monotonic() - 1
        self.assertEqual(self.request('/api/admin/session', headers=headers)[0], 401)

    def test_password_change_revokes_all_sessions_and_removes_initial_secret(self):
        one, two = self.login(), self.login()
        initial = self.store.data_dir / 'admin-access.txt'
        initial.write_text('test initial secret')
        self.assertEqual(self.post('/api/admin/password', {'current_password': 'wrong', 'new_password': 'another-test-password'}, one)[0], 400)
        self.assertEqual(self.post('/api/admin/password', {'current_password': TEST_PASSWORD, 'new_password': 'another-test-password'}, one)[0], 200)
        for headers in [one, two]:
            self.assertEqual(self.request('/api/admin/session', headers=headers)[0], 401)
        self.assertFalse(initial.exists())
        self.assertEqual(self.post('/api/admin/login', {'password': TEST_PASSWORD})[0], 401)
        self.assertEqual(self.post('/api/admin/login', {'password': 'another-test-password'})[0], 200)

    def test_external_password_reset_revokes_existing_session(self):
        headers = self.login()
        save_password(self.auth_path, 'a-new-owner-password')
        self.assertEqual(self.request('/api/admin/session', headers=headers)[0], 401)

    def test_password_reset_during_verification_does_not_authorize_old_password(self):
        import hashlib
        from admin_auth import password_record
        replacement = json.dumps(password_record('replacement-owner-password')).encode()
        original_scrypt = hashlib.scrypt
        def reset_during_verification(*args, **kwargs):
            digest = original_scrypt(*args, **kwargs)
            self.auth_path.write_bytes(replacement)
            return digest
        with patch('admin_auth.hashlib.scrypt', side_effect=reset_during_verification):
            headers = self.login()
        self.assertEqual(self.request('/api/admin/session', headers=headers)[0], 401)

    def test_invalid_status_id_and_oversized_body_do_not_change_counts(self):
        headers = self.login()
        path = '/api/admin/registrations/' + self.person['id'] + '/update'
        for data in [{'status': 'paid'}, {'status': ['confirmed']}, {'status': 'confirmed', 'slot_id': ['09-10']}]:
            self.assertEqual(self.post(path, data, headers)[0], 400)
        self.assertEqual(self.post('/api/admin/registrations/nonexistent/update', {'status': 'cancelled'}, headers)[0], 404)
        self.assertEqual(self.post(path, {'status': 'confirmed', 'extra': 'x' * 5000}, headers)[0], 413)
        self.assertEqual(self.store.public_event()['slots'][0]['available'], 17)

    def test_bootstrap_creates_private_hashed_credentials_once(self):
        directory = self.store.data_dir / 'new-owner'
        path = bootstrap_admin(directory)
        access = directory / 'admin-access.txt'
        password = access.read_text().split('Contraseña: ', 1)[1].splitlines()[0]
        self.assertNotIn(password, path.read_text())
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(access.stat().st_mode & 0o777, 0o600)
        original = path.read_bytes()
        bootstrap_admin(directory)
        self.assertEqual(path.read_bytes(), original)
        token, _ = AdminAuth(path).login(password, 'test')
        self.assertTrue(token)
        self.assertIn('; Secure', AdminAuth(path).cookie(token))
