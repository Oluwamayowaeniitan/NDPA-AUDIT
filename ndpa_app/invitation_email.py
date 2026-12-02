# Project author: Oluwamayowa

"""Opt-in email invitations for newly created and existing NDPA assignments.

Invitation messages are separate from automatic daily reminders and
from the email package sent upon questionnaire submission.
"""
import re
from datetime import date
from email.message import EmailMessage
from email.utils import formatdate

from flask import abort, current_app, flash, redirect, render_template, request, url_for

from .db import get_db, setting, utcnow
from .mailer import smtp_send
from .branding import company_name
from .security import admin_required, csrf_check, encrypt, new_link_token, token_hash
from .views import public_link, single_line

EMAIL_PATTERN = re.compile(r'[^\s@]+@[^\s@]+\.[^\s@]+\Z')

SCHEMA = """
CREATE TABLE IF NOT EXISTS invitation_history (
    id INTEGER PRIMARY KEY,
    task_id INTEGER NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    attempted_at TEXT NOT NULL,
    recipient TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('sent','failed')),
    error TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_invitation_history_task
ON invitation_history(task_id, id);
"""

def latest_invitation(task_id):
    return get_db().execute('''
        SELECT * FROM invitation_history
        WHERE task_id=? ORDER BY id DESC LIMIT 1
    ''', (task_id,)).fetchone()

def send_invitation(task):
    """Send one manually triggered invitation; require a stable public URL."""
    base = setting('public_base_url').strip().rstrip('/')
    if not base or not base.startswith(('http://', 'https://')):
        raise ValueError('Set Public base URL under Admin > Settings before emailing clients.')

    sender = setting('smtp_sender').strip()
    if not sender:
        raise ValueError('Set the SMTP sender email under Admin > Settings.')

    link = public_link(task)
    msg = EmailMessage()
    msg['From'] = sender  # smtp_send applies the NDPA Technical Audit display name
    msg['To'] = task['client_email']
    msg['Subject'] = company_name() + ' | NDPA questionnaire - ' + task['organization'][:75]
    msg['Date'] = formatdate(localtime=False)

    reply_to = setting('reply_to_email').strip()
    if reply_to:
        msg['Reply-To'] = reply_to

    msg.set_content(
        f"Hello {task['client_name']},\n\n"
        f"{company_name()} has invited you to complete the NDPA Technical Audit "
        f"Questionnaire for {task['organization']}.\n\n"
        f"Expected submission date: {task['due_date']}\n"
        f"Your private questionnaire link: {link}\n\n"
        "Please read the instructions before completing your questionnaire. "
        "You can save your answers and return later using the same link. "
        "You may also attach supporting evidence to your responses.\n\n"
        "Please keep your private link confidential. If you have questions, "
        "reply to this email.\n\n"
        f"Regards,\n{company_name()} Team\n"
    )
    smtp_send(msg)

def deliver_invitation(task):
    """Attempt delivery and keep a separate audit record; never change submission status."""
    db = get_db()
    status, error = 'sent', ''
    try:
        send_invitation(task)
    except Exception as exc:
        current_app.logger.exception('Client invitation failed for assignment %s', task['id'])
        status, error = 'failed', str(exc)[:500]

    db.execute('''
        INSERT INTO invitation_history(task_id, attempted_at, recipient, status, error)
        VALUES(?,?,?,?,?)
    ''', (task['id'], utcnow(), task['client_email'], status, error))
    db.commit()
    return status == 'sent', error

def register_invitation_routes(app):
    with app.app_context():
        db = get_db()
        db.executescript(SCHEMA)
        db.commit()

    @app.context_processor
    def invitation_template_helper():
        return {'latest_invitation': latest_invitation}

    @app.post('/admin/tasks/new/send-email')
    @admin_required
    def admin_create_and_email_task():
        csrf_check()
        organization = single_line(request.form.get('organization'), 180)
        person = single_line(request.form.get('client_name'), 150)
        email = (request.form.get('client_email') or '').strip()[:250]
        role = single_line(request.form.get('contact_role'), 140)
        due = (request.form.get('due_date') or '').strip()

        try:
            valid_due = date.fromisoformat(due).isoformat() == due
        except ValueError:
            valid_due = False

        if not organization or not person or not EMAIL_PATTERN.fullmatch(email) or not valid_due:
            flash('Enter an organization, contact, valid email and expected submission date.', 'error')
            return render_template('admin_new_task.html'), 400

        token = new_link_token()
        now = utcnow()
        db = get_db()
        cur = db.execute('''
            INSERT INTO tasks (
                organization,client_name,client_email,contact_role,
                token_hash,encrypted_token,created_at,updated_at,due_date
            ) VALUES(?,?,?,?,?,?,?,?,?)
        ''', (organization, person, email, role, token_hash(token), encrypt(token), now, now, due))
        task_id = cur.lastrowid
        db.execute('''
            INSERT INTO task_custom_questions(task_id,question_id)
            SELECT ?,id FROM custom_questions
        ''', (task_id,))
        db.commit()
        task = db.execute('SELECT * FROM tasks WHERE id=?', (task_id,)).fetchone()
        ok, error = deliver_invitation(task)
        if ok:
            flash('Assignment created and invitation email sent to ' + email + '.', 'success')
        else:
            flash('Assignment created, but invitation email failed: ' + error + '. You can still copy the link.', 'error')
        return redirect(url_for('admin_task', task_id=task_id))

    @app.post('/admin/tasks/<int:task_id>/send-email')
    @admin_required
    def admin_send_invitation(task_id):
        csrf_check()
        db = get_db()
        task = db.execute('''
            SELECT * FROM tasks WHERE id=? AND deleted_at IS NULL
        ''', (task_id,)).fetchone()
        if task is None:
            abort(404)
        if task['status'] != 'draft':
            flash('Invitations can only be sent for open assignments.', 'error')
            return redirect(url_for('admin_task', task_id=task_id))

        ok, error = deliver_invitation(task)
        flash(
            'Invitation email sent to ' + task['client_email'] + '.' if ok
            else 'Invitation delivery failed: ' + error,
            'success' if ok else 'error'
        )
        return redirect(url_for('admin_task', task_id=task_id))
