"""Client mail branding regressions. Author: Oluwamayowa.
Exercises the actual Appearance, OTP and reminder handlers on disposable data.
No SMTP connection, live licence request or deployment is made.
"""
import contextlib
from datetime import datetime, timezone, timedelta
from email import policy
from email.parser import BytesParser
import importlib.util
import os
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import patch, Mock
import zoneinfo

from cryptography.fernet import Fernet
from flask import Flask

from ndpa_app import branding, db, security


# Keep the desktop test independent of the Linux scheduler and Word exporter.
# The POSIX worker and actual exporter are used when available.
def audit_modules():
    with contextlib.ExitStack() as stack:
        try:
            zoneinfo.ZoneInfo("Africa/Lagos")
        except zoneinfo.ZoneInfoNotFoundError:
            real = zoneinfo.ZoneInfo
            def zone(key):
                return timezone(timedelta(hours=1), "WAT") if key == "Africa/Lagos" else real(key)
            stack.enter_context(patch.object(zoneinfo, "ZoneInfo", zone))
        if importlib.util.find_spec("docx") is None:
            exports = types.ModuleType("ndpa_app.car_exports")
            exports.car_document_bytes = exports.car_pdf_bytes = Mock(side_effect=AssertionError("Unexpected export"))
            sys.modules["ndpa_app.car_exports"] = exports
            stack.callback(sys.modules.pop, "ndpa_app.car_exports", None)
        if os.name == "nt":
            lock = types.SimpleNamespace(LOCK_EX=2, LOCK_NB=4, flock=Mock())
            sys.modules["fcntl"] = lock
            stack.callback(sys.modules.pop, "fcntl", None)
        from ndpa_app import (client_security, invitation_email, mailer, modular,
                              portal_updates, runner, user_management, workspace_tweaks)
        return (client_security, invitation_email, mailer, modular, portal_updates,
                runner, user_management, workspace_tweaks)


(client_security, invitation_email, mailer, modular, portal_updates,
 runner, user_management, workspace_tweaks) = audit_modules()


class ClientEmailBrandingTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.app = Flask(__name__)
        self.app.config.update(TESTING=True, SECRET_KEY="disposable",
                               DATABASE=str(self.root/"isolated.sqlite3"),
                               ENCRYPTION_KEY=Fernet.generate_key())
        self.app.teardown_appcontext(db.close_db)
        self.app.add_url_rule("/c/<token>", "client_home", lambda token: "")
        with self.app.app_context():
            db.init_db()
            con = db.get_db()
            con.executescript(user_management.SCHEMA + modular.SCHEMA)
            con.execute("INSERT INTO admins VALUES(1,'local','unused',?)", (db.utcnow(),))
            con.execute("INSERT INTO staff_access(admin_id,role,updated_at) VALUES(1,'administrator',?)",
                        (db.utcnow(),))
            db.set_settings(dict(smtp_host="smtp.example.test", smtp_sender="audit@example.test",
                                 smtp_security="none", reply_to_email="help@example.test",
                                 reminder_time="00:00", public_base_url="https://audit.example.test"))
        client_security.register_client_security(self.app)
        branding.register_branding(self.app)
        self.admin = self.app.test_client()
        with self.admin.session_transaction() as session:
            session.update(admin_id=1, csrf_token="fixture")
        self.sent = []
        guard = patch("socket.create_connection", side_effect=AssertionError("Network disabled"))
        guard.start()
        self.addCleanup(guard.stop)
        smtp = patch.object(mailer.smtplib, "SMTP")
        self.transport = smtp.start().return_value.__enter__.return_value
        self.addCleanup(smtp.stop)
        self.transport.send_message.side_effect = self.capture
        ssl = patch.object(mailer.smtplib, "SMTP_SSL", side_effect=AssertionError("Unexpected transport"))
        ssl.start()
        self.addCleanup(ssl.stop)
        self.rename("Mayor Company")
        with self.app.app_context():
            con = db.get_db()
            stamp = "2021-01-03T08:00:00+00:00"
            con.execute("""INSERT INTO tasks(organization,client_name,client_email,token_hash,
                         encrypted_token,created_at,updated_at,due_date) VALUES(?,?,?,?,?,?,?,?)""",
                        ("Mayor Company", "Ada", "ada@example.test", security.token_hash("test-link"),
                         security.encrypt("test-link"), stamp, stamp, "2035-09-10"))
            for key in ("technical","car"):
                con.execute("""INSERT INTO workspace_modules(task_id,module,due_date,assigned_at)
                             VALUES(1,?,'2035-09-10',?)""", (key,stamp))
            con.commit()
            self.task = dict(con.execute("SELECT * FROM tasks").fetchone())
        self.name = "Tros Technologies Limited"
        self.rename(self.name)

    def capture(self, msg):
        wire = msg.as_bytes(policy=policy.SMTP)
        parsed = BytesParser(policy=policy.default).parsebytes(wire)
        self.assertEqual(len(parsed.get_all("Subject", [])), 1)
        subject = str(parsed["Subject"])
        # CPython gh-124452: some parsers retain one continuation space
        # when the entire value is folded onto the line after "Subject:".
        headers = b"\r\n" + wire.partition(b"\r\n\r\n")[0]
        if b"\r\nSubject:\r\n " in headers:
            subject = subject.removeprefix(" ")
        self.assertEqual(subject, str(msg["Subject"]))
        self.sent.append((parsed, subject))

    def rename(self, name):
        response = self.admin.post("/admin/branding", data=dict(action="save_company_name",
                                   company_name=name, csrf_token="fixture"))
        self.assertEqual(response.status_code, 302)
        with self.app.app_context():
            self.assertEqual(branding.company_name(), name)

    def branded(self, captured, name):
        message, subject = captured
        self.assertEqual(message["From"].addresses[0].display_name, name)
        self.assertEqual(message["From"].addresses[0].addr_spec, "audit@example.test")
        self.assertEqual(message["To"].addresses[0].addr_spec, "ada@example.test")
        self.assertEqual(message["Reply-To"].addresses[0].addr_spec, "help@example.test")
        self.assertTrue(subject.startswith(name + " | "))
        body = message.get_content().replace("\r\n","\n")
        self.assertIn(name, body.split("Regards,")[0])
        self.assertTrue(body.rstrip().endswith("Regards,\n"+name+" Team"))
        self.assertNotIn("Mayor Company", str(message["Subject"])+body)
        return body

    def test_existing_assignment_repeated_renames_and_daily_claim(self):
        for day, name in enumerate((self.name, "Ndu & Co, Ltd", "Élan Audit Ltd"), 1):
            self.rename(name)
            when = datetime(2030, 3, day, 9, tzinfo=modular.LAGOS)
            with self.app.app_context(), patch.object(workspace_tweaks, "datetime") as clock:
                clock.now.return_value = when
                self.assertEqual(workspace_tweaks.send_workspace_reminders()["sent"], 1)
                self.assertEqual(workspace_tweaks.send_workspace_reminders()["sent"], 0)
                self.assertEqual(len(self.sent), day)
                body = self.branded(self.sent[-1], name)
                for text in ("Ada", "2035-09-10", "https://audit.example.test/c/test-link",
                             modular.MODULE_NAMES["technical"], modular.MODULE_NAMES["car"]):
                    self.assertIn(text, body)
                self.assertEqual(dict(db.get_db().execute("SELECT * FROM tasks").fetchone()), self.task)

    def test_invitations_and_corrections(self):
        with self.app.test_request_context("/"):
            invitation_email.send_invitation(self.task)
            modular._send_invitation(self.task, ["technical", "car"])
            portal_updates.notify_reopened(self.task, "Clarify the scope", "2030-10-12")
            modular._send_car_correction(self.task, "Clarify the scope", "2030-10-12")
        self.assertEqual(len(self.sent), 4)
        for i,msg in enumerate(self.sent):
            body = self.branded(msg,self.name)
            self.assertIn("https://audit.example.test/c/test-link", body)
            if i>=2:
                self.assertIn("Clarify the scope", body)
                self.assertIn("2030-10-12", body)

    def test_client_otp_with_renamed_company(self):
        client = self.app.test_client()
        with client.session_transaction() as session:
            session["csrf_token"]="fixture"
        result = client.post("/auth/client/test-link/email",
                             data=dict(csrf_token="fixture", email="ada@example.test"))
        self.assertEqual(result.status_code,302)
        self.assertEqual(len(self.sent),1)
        body=self.branded(self.sent[0],self.name)
        self.assertRegex(body,r"\b\d{6}\b")
        self.assertIn("10 minutes",body)

    def test_legacy_technical_template_and_inflight_rename(self):
        with self.app.app_context():
            self.transport.ehlo.side_effect=lambda: db.set_settings({"branding_company_name":"Next Name"})
            mailer.send_reminder(self.task, "https://audit.example.test/c/test-link")
            mailer.send_reminder(self.task, "https://audit.example.test/c/test-link")
        self.branded(self.sent[0],self.name)
        self.branded(self.sent[1],"Next Name")

    def test_ineligible_workspaces_still_skipped(self):
        with self.app.app_context():
            con=db.get_db()
            for statement in (
                "UPDATE tasks SET revoked_at='2030-01-01'",
                "UPDATE tasks SET deleted_at='2030-01-01'",
                "UPDATE workspace_modules SET reminders_enabled=0",
                "UPDATE workspace_modules SET status='submitted'",
                "UPDATE workspace_modules SET last_reopened_at='2099-01-01T10:00:00+00:00'",
            ):
                con.execute(statement)
                self.assertEqual(workspace_tweaks.send_workspace_reminders()["sent"],0)
                con.rollback()
        self.assertFalse(self.sent)

    def test_worker_resolves_registered_sender_after_app_creation(self):
        # A fresh worker imports the original sender before app creation.
        # Only CAR remains open, so the legacy Technical path cannot handle it.
        with self.app.app_context():
            con=db.get_db()
            con.execute("UPDATE tasks SET status='submitted',reminders_enabled=0")
            con.execute("UPDATE workspace_modules SET status='submitted',reminders_enabled=0 WHERE module='technical'")
            con.commit()
        stop = Mock()
        stop.is_set.side_effect=[False, True]
        stop.wait.return_value=False
        def factory():
            worker = Flask("worker")
            worker.config.update(self.app.config)
            worker.teardown_appcontext(db.close_db)
            worker.add_url_rule("/technical", "admin_technical_task", lambda: "")
            workspace_tweaks.register_workspace_tweaks(worker)
            return worker
        fake = types.ModuleType("ndpa_app.licensing")
        fake._verification = lambda: ({"kind":"trial"},"ok")
        with patch.dict(os.environ, {"NDPA_DATABASE":self.app.config["DATABASE"]}), \
             patch.dict(sys.modules, {"ndpa_app.licensing":fake, "ndpa_app.mailer":mailer}), \
             patch("ndpa_app.create_app", side_effect=factory), \
             patch.object(runner.os,"fchmod",create=True), \
             patch.object(mailer,"send_daily_reminders",side_effect=AssertionError("Legacy sender used")), \
             patch.object(modular,"send_modular_reminders"):
            self.assertEqual(runner.run_reminder_worker(stop),0)
        self.assertEqual(len(self.sent),1)
        body=self.branded(self.sent[0],self.name)
        self.assertIn(modular.MODULE_NAMES["car"], body)
        self.assertNotIn(modular.MODULE_NAMES["technical"], body)

    def test_invalid_appearance_name_cannot_change_headers(self):
        result=self.admin.post("/admin/branding", data=dict(action="save_company_name",
                               company_name="Bad\r\nBcc: other@example.test",csrf_token="fixture"))
        self.assertEqual(result.status_code,302)
        with self.app.app_context():
            self.assertEqual(branding.company_name(),self.name)
            mailer.send_reminder(self.task,"https://audit.example.test/c/test-link")
        self.branded(self.sent[0],self.name)
        message, _ = self.sent[0]
        self.assertNotIn("Bcc", message)

if __name__=="__main__":
    unittest.main()
