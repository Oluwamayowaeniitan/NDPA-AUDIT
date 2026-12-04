"""Public landing page and customer-brand preservation tests. Author: Oluwamayowa."""
from pathlib import Path
from types import SimpleNamespace
import unittest

from jinja2 import Environment, FileSystemLoader, StrictUndefined

ROOT = Path(__file__).resolve().parents[1]
TEMPLATES = ROOT / 'ndpa_app' / 'templates'
STATIC = ROOT / 'ndpa_app' / 'static'


def fake_url_for(endpoint, **kwargs):
    if endpoint == 'static':
        return '/static/' + kwargs.get('filename', '')
    mapping = {
        'documentation_home': '/documentation',
        'documentation_article': '/documentation/' + kwargs.get('slug', ''),
        'admin_login': '/admin/login',
        'admin_dashboard': '/admin',
        'branding_theme_css': '/portal-brand/theme.css',
    }
    return mapping.get(endpoint, '/' + endpoint.replace('_','-'))


class LandingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.env = Environment(loader=FileSystemLoader(str(TEMPLATES)),
                              autoescape=True, undefined=StrictUndefined)
        cls.env.globals['url_for'] = fake_url_for
        cls.env.globals['get_flashed_messages'] = lambda **kw: []

    def render(self, path):
        return self.env.get_template('index.html' if path == '/' else 'base.html').render(
            csrf_token='test-csrf',
            branding_theme_version='1',
            branding_logo_url='/portal-brand/customer-logo.png',
            branding_company_name='Sample Customer Ltd',
            request=SimpleNamespace(path=path),
            session={},
            staff_is_admin=False,
            license_dashboard_prompt=False,
        )

    def test_public_landing_uses_standard_tros_logo(self):
        html = self.render('/')
        self.assertIn('alt="Tros Technologies logo"', html)
        self.assertIn('/static/tros-logo.png', html)
        self.assertNotIn('customer-logo.png', html)
        self.assertNotIn('Sample Customer Ltd', html)

    def test_landing_uses_styles_only_on_homepage(self):
        self.assertIn('/static/landing.css', self.render('/'))
        self.assertNotIn('/static/landing.css', self.render('/admin/login'))

    def test_customer_logo_remains_everywhere_else(self):
        for path in ['/admin/login', '/admin', '/client/example', '/auth/client/example']:
            with self.subTest(path=path):
                html = self.render(path)
                self.assertIn('/portal-brand/customer-logo.png', html)
                self.assertIn('Sample Customer Ltd', html)
                self.assertNotIn('alt="Tros Technologies logo"', html)

    def test_documentation_and_admin_links(self):
        html = self.render('/')
        for url in ('/documentation', '/documentation/technical',
                    '/documentation/car', '/documentation/client-access', '/admin/login'):
            self.assertIn('href="'+url+'"', html)

    def test_content_is_semantic_and_safe(self):
        html = self.render('/')
        self.assertIn('id="landing-title"', html)
        self.assertIn('Technical Audit', html)
        self.assertIn('Compliance Audit Returns', html)
        self.assertIn('Have an invitation link?', html)
        self.assertIn('No customer data shown', html)
        self.assertNotIn('<form ', html)

    def test_css_and_logo_assets_present(self):
        self.assertTrue((STATIC/'landing.css').exists())
        self.assertTrue((STATIC/'tros-logo.png').exists())


if __name__ == '__main__':
    unittest.main()
