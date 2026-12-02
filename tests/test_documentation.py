# Project author: Oluwamayowa
"""Offline documentation tests; safe on Windows without Flask installed."""
from pathlib import Path
from jinja2 import Environment, FileSystemLoader, StrictUndefined
import ast
import html
import sys
import types
import unittest
from unittest.mock import patch
import importlib.util

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / 'ndpa_app'


def module_data():
    stub = types.ModuleType('flask')
    stub.abort = lambda code: (_ for _ in ()).throw(ValueError(code))
    stub.render_template = lambda *a, **k: (a, k)
    stub.url_for = lambda *a, **k: None
    stub.redirect = lambda *a, **k: None
    spec = importlib.util.spec_from_file_location('ndpa_docs_test_module', SRC / 'documentation.py')
    module = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, {'flask': stub}):
        spec.loader.exec_module(module)
    return module


class DocumentationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.docs = module_data()
        cls.env = Environment(loader=FileSystemLoader(str(SRC / 'templates')),
                              autoescape=True, undefined=StrictUndefined)

    def test_article_count_and_unique_slugs(self):
        self.assertEqual(len(self.docs.ARTICLES), 24)
        self.assertEqual(len(self.docs.BY_SLUG), len(self.docs.ARTICLES))
        for article in self.docs.ARTICLES:
            self.assertRegex(article['slug'], r'^[a-z][a-z0-9-]+$')

    def test_each_article_template_exists(self):
        for article in self.docs.ARTICLES:
            with self.subTest(article=article['slug']):
                file = SRC / 'templates' / 'documentation' / 'articles' / (article['slug'] + '.html')
                self.assertTrue(file.is_file(), str(file))
                self.assertIn('<h2', file.read_text(encoding='utf-8'))

    def test_templates_parse(self):
        for file in (SRC / 'templates' / 'documentation').rglob('*.html'):
            with self.subTest(template=file.name):
                self.env.parse(file.read_text(encoding='utf-8'))

    def test_every_article_renders_without_login(self):
        urls = {'documentation_home':'/documentation', 'documentation_article':'/documentation/{slug}',
                'admin_dashboard':'/admin', 'admin_login':'/admin/login', 'index':'/'}
        def url_for(name, **kwargs):
            if name == 'static':
                return '/static/' + kwargs['filename']
            return urls[name].format(**kwargs)
        for pos, article in enumerate(self.docs.ARTICLES):
            with self.subTest(article=article['slug']):
                page = self.env.get_template('documentation/article.html').render(
                    groups=self.docs.GROUPS, articles=self.docs.ARTICLES, current=article,
                    position=pos, previous=self.docs.ARTICLES[pos-1] if pos else None,
                    next_article=self.docs.ARTICLES[pos+1] if pos+1 < len(self.docs.ARTICLES) else None,
                    session={}, url_for=url_for)
                self.assertIn(article['title'], html.unescape(page))
                self.assertIn('/static/tros-logo.png', page)
                self.assertIn('Documentation home', page)
        home = self.env.get_template('documentation/home.html').render(
            groups=self.docs.GROUPS, articles=self.docs.ARTICLES, current=None,
            session={}, url_for=url_for)
        self.assertIn('id="docs-search"', home)
        self.assertIn('/documentation/installation', home)

    def test_unknown_document_slug_is_rejected(self):
        class StubApp:
            def __init__(self): self.routes = {}
            def get(self, path):
                def record(function): self.routes[path] = function; return function
                return record
        app = StubApp()
        self.docs.register_documentation(app)
        with self.assertRaises(ValueError) as context:
            app.routes['/documentation/<slug>']('../secret')
        self.assertEqual(context.exception.args[0], 404)

    def test_documentation_is_public_even_during_expiry(self):
        licensing = (SRC / 'licensing.py').read_text(encoding='utf-8')
        self.assertIn("'/documentation'", licensing)
        self.assertIn("path.startswith('/documentation/')", licensing)

    def test_entrypoints_present_in_landing_and_menus(self):
        index = (SRC / 'templates' / 'index.html').read_text(encoding='utf-8')
        base = (SRC / 'templates' / 'base.html').read_text(encoding='utf-8')
        self.assertIn("url_for('documentation_home')", index)
        self.assertGreaterEqual(base.count("url_for('documentation_home')"), 2)

    def test_standard_tros_logo_used(self):
        self.assertTrue((SRC/'static'/'tros-logo.png').exists())
        layout = (SRC/'templates'/'documentation'/'layout.html').read_text(encoding='utf-8')
        self.assertIn("filename='tros-logo.png'", layout)


if __name__ == '__main__':
    unittest.main()
