"""Regression checks for post-login licence onboarding. Author: Oluwamayowa."""
from pathlib import Path
import unittest
import jinja2

ROOT = Path(__file__).resolve().parents[1]
LICENSING = (ROOT / 'ndpa_app' / 'licensing.py').read_text(encoding='utf-8')
BASE = (ROOT / 'ndpa_app' / 'templates' / 'base.html').read_text(encoding='utf-8')
LICENSE_PAGE = (ROOT / 'ndpa_app' / 'templates' / 'license_settings.html').read_text(encoding='utf-8')
USER_MANAGEMENT = (ROOT / 'ndpa_app' / 'user_management.py').read_text(encoding='utf-8')


class LicensingLoginFlowTests(unittest.TestCase):
    def test_public_home_and_login_do_not_show_license_restriction(self):
        self.assertIn("('/', '/health', '/healthz', '/favicon.ico')", LICENSING)
        self.assertIn("('/admin/login', '/admin/logout', '/admin/verify',", LICENSING)

    def test_first_login_popup_writes_existing_staff_access_email(self):
        self.assertIn("@app.post('/admin/profile/email')", LICENSING)
        self.assertIn("UPDATE staff_access SET email=?, updated_at=? WHERE admin_id=?", LICENSING)
        self.assertIn("url_for('admin_profile_email')", BASE)
        self.assertIn('Complete your administrator profile', BASE)
        self.assertIn('saved directly to the existing email field in', BASE)
        self.assertNotIn("def licensing_set_email():", LICENSING)
        self.assertNotIn("@app.post('/admin/license/email')", LICENSING)
        self.assertNotIn("name=\"licensing_email\"", BASE + LICENSE_PAGE)

    def test_trial_registration_is_after_login_and_uses_profile_email(self):
        self.assertIn("request.endpoint == 'admin_dashboard'", LICENSING)
        self.assertIn("result = _auto_register_trial()", LICENSING)
        self.assertIn("return 'awaiting_admin_email'", LICENSING)
        self.assertIn("email = _primary_admin_email()", LICENSING)
        self.assertNotIn("NDPA license startup:", LICENSING)

    def test_valid_entitlement_suppresses_dashboard_popup(self):
        prompt = LICENSING.split("def license_dashboard_prompt():", 1)[1].split("@app.get('/admin/license')", 1)[0]
        self.assertLess(prompt.index("if entitlement:"), prompt.index("if primary_admin and reason == 'not_registered'"))
        self.assertIn("return {'license_dashboard_prompt': None}", prompt)

    def test_expired_license_is_shown_only_after_staff_authentication(self):
        guard = LICENSING.split("def license_access_guard():", 1)[1].split("@app.context_processor", 1)[0]
        self.assertIn("if path.startswith('/admin') and not session.get('admin_id'):", guard)
        self.assertIn("if path.startswith('/admin') and session.get('admin_id'):", guard)
        self.assertIn("request.method in ('GET', 'HEAD', 'OPTIONS')", guard)

    def test_session_heartbeat_is_not_intercepted_by_license_guard(self):
        self.assertIn("'admin_session_heartbeat'", LICENSING)
        self.assertIn("'admin_session_idle_logout'", LICENSING)
        self.assertIn("fetch('/admin/session/heartbeat'", (ROOT / 'ndpa_app' / 'static' / 'staff_session_clock.js').read_text())

    def test_paid_license_requests_use_primary_admin_users_profile_email(self):
        self.assertIn("account_email = _primary_admin_email()", LICENSING)
        self.assertIn("profile_email = _primary_admin_email()", LICENSING)
        self.assertIn("Administrator email (Users profile)", LICENSE_PAGE)
        self.assertIn("UPDATE staff_access SET display_name=?,email=?,role=?", USER_MANAGEMENT)

    def test_templates_parse(self):
        env = jinja2.Environment()
        for path in (ROOT / 'ndpa_app' / 'templates').glob('*.html'):
            env.from_string(path.read_text(encoding='utf-8'))


if __name__ == '__main__':
    unittest.main()
