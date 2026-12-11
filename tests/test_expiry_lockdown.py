"""Web access regression tests for an expired NDPA trial / paid licence.

Project author: Oluwamayowa. Run on Ubuntu using the existing NDPA venv.
All routes and licensing state are test doubles; no production data is read.
"""
import unittest
import sys
import types
from pathlib import Path
from unittest.mock import patch

from flask import Flask, jsonify, session
import ndpa_app
from ndpa_app.license_lockdown import register_license_lockdown


class ExpiryLockdownTests(unittest.TestCase):
    def setUp(self):
        root = Path(__file__).resolve().parents[1] / 'ndpa_app'
        self.app = Flask(__name__,
                         template_folder=str(root / 'templates'),
                         static_folder=str(root / 'static'))
        self.app.config.update(TESTING=True,SECRET_KEY='unit-test-only')

        @self.app.get('/')
        def home():
            return 'public landing'

        @self.app.route('/admin/login', methods=['GET', 'POST'])
        def admin_login():
            return 'login screen'

        @self.app.route('/admin/verify', methods=['GET', 'POST'], endpoint='admin_mfa_challenge')
        def verify():
            return 'mfa screen'

        @self.app.post('/admin/logout', endpoint='admin_logout')
        def signout():
            return 'signed out'

        @self.app.get('/admin', endpoint='admin_dashboard')
        def dashboard():
            return 'DASHBOARD SHOULD NEVER APPEAR WHEN EXPIRED'

        @self.app.get('/admin/settings', endpoint='admin_settings')
        def settings():
            return 'SETTINGS SHOULD NEVER APPEAR WHEN EXPIRED'

        @self.app.route('/admin/license', endpoint='licensing_page')
        def licensing_page():
            return 'OLD LICENSING PAGE WITH DASHBOARD NAVIGATION'

        @self.app.post('/admin/license/challenge', endpoint='licensing_challenge')
        def challenge():
            return jsonify(ok=True)

        @self.app.post('/admin/license/activate', endpoint='licensing_activate')
        def activate():
            return jsonify(ok=True)

        @self.app.get('/client/some-token')
        def client_workspace():
            return 'SENSITIVE CLIENT DATA'

        @self.app.post('/client/some-token/submit')
        def submit_client():
            return 'SUBMISSION ACCEPTED'

        @self.app.post('/api/private')
        def private_api():
            return jsonify(secret='data')

        @self.app.get('/healthz')
        def healthz():
            return jsonify(ok=True)

        register_license_lockdown(self.app)
        self.client = self.app.test_client()
        # Test-only stand-in for the NDPA licensing service. On Windows the real
        # licensing.py imports Linux-only fcntl. We must test the lockdown guard
        # without importing the live licensing module or touching licence data.
        fake_licensing = types.ModuleType('ndpa_app.licensing')
        fake_licensing._verification = lambda: (None, 'trial_expired')
        fake_licensing._is_supervisor = lambda: True
        fake_licensing._read_state = lambda: {'email': 'admin@example.test'}

        module_patcher = patch.dict(sys.modules, {
            'ndpa_app.licensing': fake_licensing,
        })
        module_patcher.start()
        self.addCleanup(module_patcher.stop)

        attribute_patcher = patch.object(
            ndpa_app, 'licensing', fake_licensing, create=True,
        )
        attribute_patcher.start()
        self.addCleanup(attribute_patcher.stop)

        self.patchers = [
            patch('ndpa_app.licensing._verification', return_value=(None, 'trial_expired')),
            patch('ndpa_app.licensing._is_supervisor', return_value=True),
            patch('ndpa_app.licensing._read_state', return_value={'email':'admin@example.test'}),
        ]
        for p in self.patchers:p.start()
        self.addCleanup(lambda: [p.stop() for p in reversed(self.patchers)])

    def sign_in(self):
        with self.client.session_transaction() as s:
            s['admin_id'] = 1
            s['csrf_token'] = 'UNIT-TEST-CSRF'

    def test_owner_gets_activation_only_not_dashboard(self):
        self.sign_in()
        response = self.client.get('/admin')
        self.assertEqual(response.status_code, 303)
        self.assertTrue(response.headers['Location'].endswith('/admin/license'))
        page = self.client.get('/admin/license')
        self.assertEqual(page.status_code, 423)
        html = page.get_data(as_text=True)
        self.assertIn('Your seven-day trial has expired', html)
        self.assertIn('name="license_key"', html)
        self.assertIn('name="otp"', html)
        self.assertIn('data-license-challenge-form', html)
        self.assertIn('admin@example.test', html)
        self.assertNotIn('Continue to dashboard', html)
        self.assertNotIn('Workspaces', html)
        self.assertNotIn('OLD LICENSING PAGE', html)
        self.assertNotIn('href="/admin"', html)

    def test_paid_expiry_copy(self):
        with patch('ndpa_app.licensing._verification', return_value=(None, 'license_expired')):
            self.sign_in()
            self.assertIn('Your licence has expired', self.client.get('/admin/license').get_data(as_text=True))

    def test_admin_direct_pages_and_api_are_blocked(self):
        self.sign_in()
        self.assertEqual(self.client.get('/admin/settings').status_code, 303)
        response = self.client.post('/api/private')
        self.assertEqual(response.status_code, 423)
        self.assertEqual(response.json['ok'], False)
        response = self.client.get('/client/some-token')
        self.assertEqual(response.status_code, 423)
        self.assertNotIn('SENSITIVE CLIENT DATA', response.get_data(as_text=True))

    def test_client_cannot_view_or_submit(self):
        page = self.client.get('/client/some-token')
        self.assertEqual(page.status_code, 423)
        self.assertNotIn('license_key', page.get_data(as_text=True))
        self.assertNotIn('SENSITIVE CLIENT DATA', page.get_data(as_text=True))
        self.assertEqual(self.client.post('/client/some-token/submit').status_code, 423)

    def test_unauthed_login_mfa_and_health_still_work(self):
        self.assertEqual(self.client.get('/admin/login').status_code, 200)
        self.assertEqual(self.client.get('/admin/verify').status_code, 200)
        self.assertEqual(self.client.get('/healthz').json['ok'], True)

    def test_expired_owner_can_challenge_and_activate(self):
        self.sign_in()
        self.assertTrue(self.client.post('/admin/license/challenge').json['ok'])
        self.assertTrue(self.client.post('/admin/license/activate').json['ok'])

    def test_nonowner_cannot_see_key_form(self):
        with patch('ndpa_app.licensing._is_supervisor', return_value=False):
            self.sign_in()
            result = self.client.get('/admin/license')
            self.assertEqual(result.status_code, 423)
            self.assertNotIn('name="license_key"',result.get_data(as_text=True))
            self.assertIn('Only an authorised administrator', result.get_data(as_text=True))

    def test_valid_licence_leaves_current_routes_untouched(self):
        with patch('ndpa_app.licensing._verification', return_value=({'kind':'license'},'')):
            self.sign_in()
            self.assertEqual(self.client.get('/admin').status_code, 200)
            self.assertEqual(self.client.get('/admin/settings').status_code, 200)
            self.assertEqual(self.client.get('/client/some-token').status_code, 200)

    def test_public_anonymous_login_does_not_show_expiry(self):
        self.assertEqual(self.client.get('/').status_code, 200)
        self.assertNotIn('expired', self.client.get('/').get_data(as_text=True))

    def test_pending_otp_reopens_after_refresh(self):
        self.sign_in()
        with self.client.session_transaction() as s:
            s['licensing_pending_key'] = 'temporary-ciphertext'
        html = self.client.get('/admin/license').get_data(as_text=True)
        self.assertIn('data-auto-open="true"', html)


if __name__=='__main__':unittest.main()
