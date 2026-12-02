"""Regression tests for trial and paid-license details. Author: Oluwamayowa."""
from pathlib import Path
import re
import unittest

import jinja2


ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = (ROOT / 'ndpa_app' / 'templates' / 'license_settings.html').read_text(encoding='utf-8')
LICENSING = (ROOT / 'ndpa_app' / 'licensing.py').read_text(encoding='utf-8')


class LicenseSubscriptionDisplayTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Render the real content block in a deliberately minimal base template.
        # No network, live database or existing licence state is required.
        env = jinja2.Environment(
            loader=jinja2.DictLoader({
                'base.html': '{% block content %}{% endblock %}',
                'license_settings.html': TEMPLATE,
            }),
            autoescape=True,
            undefined=jinja2.StrictUndefined,
        )
        env.filters['lic_utc'] = lambda value: '2030-01-01 12:00 UTC' if value else '—'
        env.globals['url_for'] = lambda endpoint, **kwargs: '/fake/' + endpoint
        cls.template = env.get_template('license_settings.html')

    def render_state(self, token, current=None, state=None, reason=''):
        state = state if state is not None else {'serial': None, 'email': 'admin@example.test'}
        return self.template.render(
            license_entitlement=token,
            current=current,
            state=state,
            reason=reason,
            login_username='admin',
            installation_id='unit-test-identity',
            counts={'users': 1, 'workspaces': 0},
            trial_max_users=1,
            trial_max_workspaces=5,
            account_email='admin@example.test',
            primary_admin_id=1,
            is_owner=False,
            csrf_token='test-csrf',
            session={},
        )

    def test_controller_exposes_signed_entitlement(self):
        # Prevent regression to the old undefined `token` Jinja variable.
        self.assertIn('license_entitlement=token', LICENSING)
        self.assertNotIn('token.max_users', TEMPLATE)
        self.assertNotIn('token.max_workspaces', TEMPLATE)
        self.assertNotIn('token.expires_at', TEMPLATE)

    def test_active_trial_shows_reference_and_expiry_without_subscription_card(self):
        trial = {'kind': 'trial', 'expires_at': 1893499200, 'max_users': 1, 'max_workspaces': 5}
        html = self.render_state(trial, current=trial)
        self.assertRegex(html, r'License reference</p>\s*<p><strong>Trial</strong>')
        self.assertIn('Trial expiry date (UTC)', html)
        self.assertIn('2030-01-01 12:00 UTC', html)
        self.assertNotIn('<h2>Subscription</h2>', html)
        self.assertNotIn('Trial / not activated', html)
        self.assertRegex(html, r'1</strong> / 1 staff users')
        self.assertRegex(html, r'0</strong> / 5 client workspaces')

    def test_expired_trial_still_shows_original_expiry_date(self):
        trial = {'kind': 'trial', 'expires_at': 1893499200, 'max_users': 1, 'max_workspaces': 5}
        html = self.render_state(trial, current=None, reason='trial_expired')
        self.assertIn('Your seven-day trial has expired', html)
        self.assertIn('Trial expiry date (UTC)', html)
        self.assertIn('2030-01-01 12:00 UTC', html)
        self.assertNotIn('<h2>Subscription</h2>', html)

    def test_paid_license_retains_subscription_panel_with_real_quotas(self):
        paid = {'kind': 'license', 'serial': 'NDPA-PAID-UNITTEST',
                'expires_at': 1893499200, 'max_users': 17, 'max_workspaces': 40}
        html = self.render_state(paid, current=paid, state={'serial': 'NDPA-PAID-UNITTEST', 'email': 'admin@example.test'})
        self.assertIn('<h2>Subscription</h2>', html)
        self.assertIn('Active license', html)
        self.assertIn('License expiry date (UTC)', html)
        self.assertIn('2030-01-01 12:00 UTC', html)
        self.assertIn('NDPA-PAID-UNITTEST', html)
        self.assertRegex(html, r'1</strong> / 17 staff users')
        self.assertRegex(html, r'0</strong> / 40 client workspaces')
        self.assertNotIn('Paid subscriptions last 365 days', html)
        self.assertNotIn('Every existing paid installation', html)

    def test_paid_expired_status_is_not_mislabeled_active(self):
        paid = {'kind': 'license', 'serial': 'NDPA-PAID-UNITTEST',
                'expires_at': 1893499200, 'max_users': 17, 'max_workspaces': 40}
        html = self.render_state(paid, current=None, reason='license_expired')
        self.assertIn('License inactive', html)
        self.assertNotIn('Active license', html)
        self.assertIn('2030-01-01 12:00 UTC', html)

    def test_unregistered_installation_does_not_claim_trial(self):
        html = self.render_state(token=None, current=None, reason='not_registered')
        self.assertIn('<strong>Not activated</strong>', html)
        self.assertNotIn('Trial expiry date (UTC)', html)
        self.assertNotIn('<h2>Subscription</h2>', html)


if __name__ == '__main__':
    unittest.main()
