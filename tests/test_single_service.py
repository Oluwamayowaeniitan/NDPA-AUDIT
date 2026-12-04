"""Dependency-free checks for NDPA single-service runner, author: Oluwamayowa."""
import contextlib
import importlib.util
import os
import pathlib
import sys
import tempfile
import threading
import types
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
RUNNER = ROOT / 'ndpa_app' / 'runner.py'


def load_runner():
    spec = importlib.util.spec_from_file_location('ndpa_app.runner', RUNNER)
    module = importlib.util.module_from_spec(spec)
    # The NDPA service runs on Linux, where fcntl provides POSIX file locks.
    # Windows has no fcntl, so supply a test-only shim while importing the
    # runner. The production runner.py is deliberately NOT changed.
    if os.name == 'nt':
        fake_fcntl = types.ModuleType('fcntl')
        fake_fcntl.LOCK_EX = 2
        fake_fcntl.LOCK_NB = 4
        fake_fcntl.flock = mock.Mock()
        with mock.patch.dict(sys.modules, {'fcntl': fake_fcntl}):
            spec.loader.exec_module(module)
    else:
        spec.loader.exec_module(module)
    return module


class SchedulerTests(unittest.TestCase):
    def test_next_minute_boundaries(self):
        runner = load_runner()
        self.assertAlmostEqual(runner._next_minute_delay(120.0), 60)
        self.assertAlmostEqual(runner._next_minute_delay(121.5), 58.5)
        self.assertAlmostEqual(runner._next_minute_delay(179.0), 1.0)

    def _worker_cycle(self, entitlement):
        runner = load_runner()
        base = types.ModuleType('ndpa_app')
        base.__path__ = [str(ROOT / 'ndpa_app')]
        base.create_app = lambda: types.SimpleNamespace(app_context=contextlib.nullcontext)
        license_module = types.ModuleType('ndpa_app.licensing')
        license_module._verification = lambda: (entitlement, 'not_registered' if entitlement is None else 'ok')
        sent = []
        mail = types.ModuleType('ndpa_app.mailer')
        mail.send_daily_reminders = lambda: sent.append(True) or {'sent': 0, 'failed': 0}

        class StopOnSecondWait:
            def __init__(self):
                self.attempts = 0
            def is_set(self):
                return self.attempts > 1
            def wait(self, _delay):
                self.attempts += 1
                return self.attempts > 1

        with tempfile.TemporaryDirectory() as root:
            with mock.patch.dict(os.environ, {'NDPA_DATABASE': root + '/ndpa.sqlite3'}), \
                 mock.patch.dict(sys.modules, {
                    'ndpa_app': base,
                    'ndpa_app.licensing': license_module,
                    'ndpa_app.mailer': mail,
                 }), \
                 mock.patch.object(runner, '_next_minute_delay', return_value=0), \
                 mock.patch.object(runner.os, 'fchmod', create=True):
                result = runner.run_reminder_worker(StopOnSecondWait())
        return result, sent

    def test_signed_entitlement_required_before_reminders(self):
        result, sent = self._worker_cycle(None)
        self.assertEqual(result, 0)
        self.assertFalse(sent)

    def test_entitled_reminder_cycle_executes(self):
        result, sent = self._worker_cycle({'kind': 'trial'})
        self.assertEqual(result, 0)
        self.assertEqual(len(sent), 1)

    def test_lock_prevents_second_reminder_worker(self):
        runner = load_runner()
        with tempfile.TemporaryDirectory() as tmp:
            path = pathlib.Path(tmp) / '.ndpa-reminders-worker.lock'
            with path.open('a+b') as handle:
                base = types.ModuleType('ndpa_app')
                base.__path__ = [str(ROOT/'ndpa_app')]
                base.create_app = lambda: types.SimpleNamespace(app_context=contextlib.nullcontext)
                license_module = types.ModuleType('ndpa_app.licensing')
                license_module._verification = lambda: (None,'not_registered')
                mail = types.ModuleType('ndpa_app.mailer')
                mail.send_daily_reminders = lambda: {'sent': 0, 'failed': 0}

                # POSIX: verify an actual advisory lock conflict. Windows:
                # simulate the flock conflict, since Windows lacks fcntl.
                if os.name == 'nt':
                    locking = mock.patch.object(runner.fcntl, 'flock', side_effect=BlockingIOError)
                else:
                    import fcntl
                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    locking = contextlib.nullcontext()

                with locking, \
                     mock.patch.object(runner.os, 'fchmod', create=True), \
                     mock.patch.dict(os.environ, {'NDPA_DATABASE': tmp+'/ndpa.sqlite3'}), \
                     mock.patch.dict(sys.modules, {'ndpa_app': base,'ndpa_app.licensing': license_module,'ndpa_app.mailer': mail}):
                    result = runner.run_reminder_worker(threading.Event())
                self.assertEqual(result, 2)

    def test_supervisor_reports_child_failure(self):
        runner = load_runner()
        class FakeProcess:
            def __init__(self, pid, status):
                self.pid, self.status = pid, status
            def poll(self):
                return self.status
            def wait(self, timeout=None):
                self.status = 0 if self.status is None else self.status
                return self.status
        processes = [FakeProcess(10001,1),FakeProcess(10002,None)]
        def make_process(*args,**kwargs):
            return processes.pop(0)
        with mock.patch.object(runner.subprocess,'Popen',side_effect=make_process), \
             mock.patch.object(runner.os,'killpg',return_value=None,create=True), \
             mock.patch.object(runner.signal,'signal'):
            self.assertEqual(runner.run_supervisor(),1)

    def test_paid_activation_can_use_saved_email_without_trial_entitlement(self):
        data = (ROOT / 'ndpa_app' / 'licensing.py').read_text()
        self.assertIn("account_email = _primary_admin_email()",data)
        self.assertIn("profile_email = _primary_admin_email()",data)
        self.assertIn("session['licensing_pending_email'] = account_email",data)
        self.assertIn("_commit_entitlement(result['entitlement'], email=account_email)",data)
        page=(ROOT/'ndpa_app'/'templates'/'license_settings.html').read_text()
        self.assertIn('{% if account_email %}', page)

    def test_reminder_branding_is_in_function_scope(self):
        data = (ROOT / 'ndpa_app' / 'mailer.py').read_text()
        reminder = data.split('def send_reminder(task, link):', 1)[1].split('def _lagos_date(', 1)[0]
        self.assertIn('from .branding import company_name', reminder)

    def test_unit_contains_single_internal_entrypoint(self):
        service = (ROOT / 'deploy' / 'ndpa-audit.service').read_text()
        self.assertEqual(service.count('ExecStart='),1)
        self.assertIn('python -m ndpa_app.runner', service)
        self.assertNotIn('ndpa-reminders.timer',service)
        script = (ROOT/'scripts'/'install_ndpa.sh').read_text()
        self.assertIn('systemctl enable --now ndpa-audit.service',script)
        self.assertNotIn('systemctl enable --now ndpa-reminders',script)

    def test_admin_creation_allows_missing_email_but_inserts_role(self):
        data = (ROOT/'manage.py').read_text()
        self.assertIn('INSERT OR IGNORE INTO staff_access',data)
        self.assertNotIn('a.add_argument(\'--email\'',data)
        self.assertIn('After first login, enter the administrator email in the popup',data)

    def test_first_login_email_is_saved_to_existing_users_profile(self):
        data = (ROOT/'ndpa_app'/'licensing.py').read_text()
        self.assertIn("@app.post('/admin/profile/email')", data)
        self.assertIn('def admin_profile_email():', data)
        self.assertIn("UPDATE staff_access SET email=?, updated_at=? WHERE admin_id=?", data)
        self.assertIn("if not _is_supervisor() or not _is_primary_admin_session():", data)
        self.assertNotIn("def licensing_set_email():", data)
        self.assertNotIn("@app.post('/admin/license/email')", data)
        base = (ROOT/'ndpa_app'/'templates'/'base.html').read_text()
        self.assertIn("url_for('admin_profile_email')", base)
        self.assertIn('Complete your administrator profile', base)
        page=(ROOT/'ndpa_app'/'templates'/'license_settings.html').read_text()
        self.assertNotIn("url_for('licensing_set_email')", page)
        self.assertIn('Administrator email (Users profile)', page)

    def test_license_guard_allows_public_login_and_dashboard_without_entitlement(self):
        data = (ROOT/'ndpa_app'/'licensing.py').read_text()
        self.assertIn("('/', '/health', '/healthz', '/favicon.ico')", data)
        self.assertIn("if request.method in ('GET', 'HEAD', 'OPTIONS'):", data)
        self.assertIn("'admin_session_heartbeat'", data)
        self.assertNotIn("return redirect(url_for('licensing_page'))\n        if path.startswith('/api/')", data)
        self.assertIn("request.endpoint == 'admin_dashboard'", data)
        self.assertIn("session['ndpa_license_notice_seen'] = True", data)

    def test_trial_registration_is_deferred_until_authenticated_dashboard(self):
        data = (ROOT/'ndpa_app'/'licensing.py').read_text()
        self.assertIn("request.endpoint == 'admin_dashboard'", data)
        self.assertIn("result = _auto_register_trial()", data)
        self.assertIn("return 'awaiting_admin_email'", data)
        self.assertNotIn("NDPA license startup:", data)
        self.assertIn("_sync_legacy_owner_email()", data)


if __name__ == '__main__':
    unittest.main()
