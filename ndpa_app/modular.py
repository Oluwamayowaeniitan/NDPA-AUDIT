# Project author: Oluwamayowa
"""Modular NDPA workspaces: existing Technical Audit + NDPC Compliance Audit Returns.

Additive, single-database extension. Legacy technical answers/attachments retain their
original tables, IDs, and URL paths. CAR has its own answers and export pipeline.
"""
import io
import json
import re
import secrets
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from email.utils import formataddr
from pathlib import Path
from urllib.parse import quote
from zoneinfo import ZoneInfo

from flask import (abort, current_app, flash, jsonify, redirect, render_template,
                   request, send_file, session, url_for)

from .db import get_db, setting, set_settings, utcnow
from .security import (admin_required, csrf_check, decrypt, encrypt,
                       get_task_for_token, new_link_token, token_hash)
from .mailer import client_message, smtp_send
from .branding import company_name
from . import views
from .car_exports import car_document_bytes, car_pdf_bytes

TECH = 'technical'
CAR = 'car'
LAGOS = ZoneInfo('Africa/Lagos')
MODULE_NAMES = {TECH: 'NDPA Technical Audit', CAR: 'NDPC Compliance Audit Returns (CAR)'}

SCHEMA = '''
CREATE TABLE IF NOT EXISTS workspace_modules (
    task_id INTEGER NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    module TEXT NOT NULL CHECK(module IN ('technical','car')),
    status TEXT NOT NULL DEFAULT 'draft' CHECK(status IN ('draft','submitted')),
    due_date TEXT NOT NULL,
    assigned_at TEXT NOT NULL,
    submitted_at TEXT,
    correction_note TEXT NOT NULL DEFAULT '',
    last_reopened_at TEXT,
    reminders_enabled INTEGER NOT NULL DEFAULT 1,
    email_status TEXT NOT NULL DEFAULT 'not_sent',
    email_error TEXT NOT NULL DEFAULT '',
    PRIMARY KEY(task_id,module)
);
CREATE TABLE IF NOT EXISTS car_answers (
    task_id INTEGER NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    question_id TEXT NOT NULL,
    answer_json TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY(task_id,question_id)
);
CREATE TABLE IF NOT EXISTS car_profile (
    task_id INTEGER NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    field_id TEXT NOT NULL,
    field_value TEXT NOT NULL,
    PRIMARY KEY(task_id,field_id)
);
CREATE TABLE IF NOT EXISTS workspace_notifications (
    id INTEGER PRIMARY KEY,
    task_id INTEGER NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    module TEXT NOT NULL,
    message TEXT NOT NULL,
    created_at TEXT NOT NULL,
    read_at TEXT
);
CREATE TABLE IF NOT EXISTS car_revisions (
    id INTEGER PRIMARY KEY,
    task_id INTEGER NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    revision INTEGER NOT NULL,
    submitted_at TEXT NOT NULL,
    reopened_at TEXT NOT NULL,
    correction_note TEXT NOT NULL,
    word_file TEXT NOT NULL,
    pdf_file TEXT NOT NULL,
    UNIQUE(task_id,revision)
);
CREATE TABLE IF NOT EXISTS module_reminder_log (
    task_id INTEGER NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    module TEXT NOT NULL,
    day TEXT NOT NULL,
    status TEXT NOT NULL,
    attempted_at TEXT NOT NULL,
    error TEXT NOT NULL DEFAULT '',
    PRIMARY KEY(task_id,module,day)
);
'''


def _now_lagos():
    return datetime.now(LAGOS)


def _parse_time(s):
    if not s:
        return None
    d = datetime.fromisoformat(s.replace('Z', '+00:00'))
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def _due_status(m):
    if m['status'] == 'submitted':
        return 'Submitted'
    if m['last_reopened_at']:
        return 'Corrections Required'
    if m['due_date'] and m['due_date'] < _now_lagos().date().isoformat():
        return 'Overdue'
    return 'On Going'


def _rows(task_id):
    return get_db().execute('SELECT * FROM workspace_modules WHERE task_id=? ORDER BY CASE module WHEN ? THEN 0 ELSE 1 END',
                            (task_id, TECH)).fetchall()


def _row(task_id, module, required=True):
    m = get_db().execute('SELECT * FROM workspace_modules WHERE task_id=? AND module=?', (task_id, module)).fetchone()
    if m is None and required:
        abort(404)
    return m


def _task(task_id):
    t = get_db().execute('SELECT * FROM tasks WHERE id=? AND deleted_at IS NULL', (task_id,)).fetchone()
    if t is None:
        abort(404)
    return t


def _client(token, module=None):
    t = get_task_for_token(token)
    if 'revoked_at' in t.keys() and t['revoked_at']:
        abort(404)
    if module:
        _row(t['id'], module)
    return t


def _all_submitted(task_id):
    modules = _rows(task_id)
    return bool(modules and all(m['status'] == 'submitted' for m in modules))


def _module_progress(task_id, module):
    if module == TECH:
        return views.progress_for(_task(task_id))
    return car_progress(task_id)


def _car_data():
    return current_app.config['CAR_QUESTIONNAIRE']


def _questions():
    return {q['id']: q for section in _car_data()['sections'] for q in section['questions']}


def _car_answers(task_id):
    return {r['question_id']: json.loads(r['answer_json'])
            for r in get_db().execute('SELECT question_id,answer_json FROM car_answers WHERE task_id=?',(task_id,))}


def _car_profile(task_id):
    return {r['field_id']: r['field_value'] for r in get_db().execute('SELECT field_id,field_value FROM car_profile WHERE task_id=?',(task_id,))}


def _active(q, answers):
    gate = q.get('gate')
    return not gate or answers.get(gate['id']) in gate['allowed']


def car_progress(task_id):
    answers = _car_answers(task_id)
    total = done = 0
    sections = []
    for section in _car_data()['sections']:
        section_total = section_done = 0
        for q in section['questions']:
            if not _active(q, answers):
                continue
            section_total += 1
            v = answers.get(q['id'])
            complete = bool(v) and (not isinstance(v, list) or bool(v))
            if complete:
                section_done += 1
        total += section_total
        done += section_done
        sections.append({'key':section['key'],'name':section['name'],
                         'total':section_total,'answered':section_done})
    return {'total':total,'answered':done,'sections':sections}


def _car_validate(question, value):
    kind = question['type']
    if kind == 'yesno':
        return value in ('Yes','No')
    if kind == 'single':
        return isinstance(value,str) and value in question['options']
    if kind == 'multi':
        return (isinstance(value,list) and bool(value) and len(value)<=len(question['options'])
                and len(value)==len(set(value)) and all(x in question['options'] for x in value))
    if kind == 'countries':
        countries = _car_data()['countries']
        return (isinstance(value,list) and 0 < len(value) <= len(countries)
                and len(value)==len(set(value)) and all(x in countries for x in value))
    return False


def _addressable_recipient(module):
    key = 'technical_notification_email' if module == TECH else 'car_notification_email'
    address = setting(key).strip()
    if module == TECH and not address:
        address = setting('notification_email').strip()
    return address


def _message(subject, recipient, body):
    sender = setting('smtp_sender').strip()
    if not recipient or not sender:
        raise RuntimeError('Configure the module submission recipient and SMTP sender in Settings.')
    msg = EmailMessage()
    msg['From'] = formataddr(('NDPA Technical Audit', sender))
    msg['To'] = recipient
    msg['Subject'] = subject
    reply = setting('reply_to_email').strip()
    if reply:
        msg['Reply-To'] = reply
    msg.set_content(body + '\n\nRegards,\n' + company_name() + ' Team\n')
    return msg


def _send_invitation(t, newly_assigned):
    from .views import public_link
    link = public_link(t)
    title = ', '.join(MODULE_NAMES[k] for k in newly_assigned)
    name = company_name()
    msg = client_message(
        t['client_email'], 'NDPA questionnaire assignment',
        f"Hello {t['client_name']},\n\n"
        f"{name} has assigned the following questionnaire(s) to you:\n{title}\n\n"
        f"Access your existing secure client workspace: {link}\n\n"
        'The portal requires email OTP verification. You can save responses and return later.',
        company=name,
    )
    smtp_send(msg)


def _send_car_correction(t, reason, deadline):
    from .views import public_link
    name = company_name()
    msg = client_message(
        t['client_email'], 'CAR questionnaire reopened for corrections',
        f"Hello {t['client_name']},\n\n{name} has reopened your NDPC Compliance Audit Returns questionnaire.\n"
        f"Corrections requested: {reason}\n\nNew expected submission date: {deadline}\n"
        f"Return to your secure client workspace: {public_link(t)}\n"
        'Your Technical Audit, if assigned, remains unchanged.',
        company=name,
    )
    smtp_send(msg)


def _send_submission(t, module):
    recipient = _addressable_recipient(module)
    body = f"A {MODULE_NAMES[module]} questionnaire has been submitted.\n\nOrganization: {t['organization']}\nContact: {t['client_name']} <{t['client_email']}>\nWorkspace ID: {t['id']}"
    msg = _message(f'{MODULE_NAMES[module]} submitted - {t["organization"][:75]}', recipient, body)
    if module == TECH:
        xlsx, zdata = views.archive_payloads(t)
        msg.add_attachment(xlsx, maintype='application',
                           subtype='vnd.openxmlformats-officedocument.spreadsheetml.sheet',
                           filename=f'Technical_Audit_{t["id"]}.xlsx')
        msg.add_attachment(zdata, maintype='application', subtype='zip', filename=f'Technical_Evidence_{t["id"]}.zip')
    else:
        data = _car_answers(t['id'])
        profile = _car_profile(t['id'])
        submitted = _row(t['id'], CAR)['submitted_at']
        msg.add_attachment(car_document_bytes(t, _car_data(), data, profile, submitted),
                           maintype='application', subtype='vnd.openxmlformats-officedocument.wordprocessingml.document',
                           filename=f'CAR_{t["id"]}.docx')
        msg.add_attachment(car_pdf_bytes(t, _car_data(), data, profile, submitted),
                           maintype='application', subtype='pdf', filename=f'CAR_{t["id"]}.pdf')
    smtp_send(msg)


def _attempt_delivery(t, module):
    db = get_db()
    try:
        _send_submission(t, module)
    except Exception as e:
        current_app.logger.exception('%s email failed on workspace %s', module, t['id'])
        db.execute('UPDATE workspace_modules SET email_status=?,email_error=? WHERE task_id=? AND module=?',
                   ('failed', str(e)[:800], t['id'], module))
        db.commit()
        return False, str(e)
    db.execute('UPDATE workspace_modules SET email_status=?,email_error=? WHERE task_id=? AND module=?',
               ('sent', '', t['id'], module))
    db.commit()
    return True, ''


def _register_module(tid, module, due, now, notify=False):
    db = get_db()
    cur = db.execute('INSERT OR IGNORE INTO workspace_modules(task_id,module,status,due_date,assigned_at) VALUES(?,?,?,?,?)',
                     (tid,module,'draft',due,now))
    if cur.rowcount:
        db.execute('INSERT INTO workspace_notifications(task_id,module,message,created_at) VALUES(?,?,?,?)',
                   (tid,module,MODULE_NAMES[module]+' has been assigned to your workspace.',now))
    return bool(cur.rowcount)


def _valid_due(due):
    try:
        return datetime.strptime(due, '%Y-%m-%d').strftime('%Y-%m-%d') == due
    except ValueError:
        return False


def _legacy_sync(task_id):
    """Sync technical status after a legacy Technical submit or reopen route."""
    db=get_db()
    t=db.execute('SELECT * FROM tasks WHERE id=?',(task_id,)).fetchone()
    if not t or not _row(task_id, TECH, False):
        return
    db.execute('''UPDATE workspace_modules
                  SET status=?, submitted_at=?, due_date=?,
                      reminders_enabled=?, email_status=?, email_error=?
                  WHERE task_id=? AND module=?''',
               (t['status'],t['submitted_at'],t['due_date'],t['reminders_enabled'],
                t['email_status'],t['email_error'],task_id,TECH))
    db.commit()


def _due_to_revoke(row, now=None):
    now = now or datetime.now(timezone.utc)
    if row['revoked_at'] or row['deleted_at'] or not _all_submitted(row['id']):
        return False
    submitted = [_parse_time(m['submitted_at']) for m in _rows(row['id'])]
    return bool(submitted and all(submitted) and now >= max(submitted) + timedelta(hours=72))


def send_modular_reminders():
    """Replaces legacy reminder loop: reminders are independent by module."""
    now = _now_lagos()
    selected = setting('reminder_time','09:00')
    if not re.fullmatch(r'(?:[01]\d|2[0-3]):[0-5]\d', selected):
        raise ValueError('Configure reminder time in Settings (HH:MM).')
    hh, mm = map(int,selected.split(':'))
    if (now.hour,now.minute) < (hh,mm):
        return {'status':'not_due_yet','sent':0,'failed':0,'skipped':0}
    db=get_db()
    entries=db.execute('''SELECT w.*, t.client_email, t.client_name, t.organization,
                               t.encrypted_token, t.revoked_at, t.deleted_at
                        FROM workspace_modules w JOIN tasks t ON t.id=w.task_id
                        WHERE w.status='draft' AND w.reminders_enabled=1
                          AND t.deleted_at IS NULL AND t.revoked_at IS NULL''').fetchall()
    tally={'sent':0,'failed':0,'skipped':0}
    for e in entries:
        when=_parse_time(e['last_reopened_at'] or e['assigned_at']).astimezone(LAGOS)
        if when.date() >= now.date():
            tally['skipped']+=1
            continue
        mark=db.execute('''INSERT OR IGNORE INTO module_reminder_log
                           (task_id,module,day,status,attempted_at) VALUES(?,?,?,?,?)''',
                        (e['task_id'],e['module'],now.date().isoformat(),'sending',utcnow()))
        db.commit()
        if not mark.rowcount:
            tally['skipped']+=1
            continue
        try:
            base=setting('public_base_url').strip().rstrip('/')
            if not base or not base.startswith(('https://','http://')):
                raise RuntimeError('Configure the public base URL for reminders.')
            link=base+'/c/'+quote(decrypt(e['encrypted_token']),safe='')
            name = company_name()
            msg = client_message(
                e['client_email'], f'Reminder: {MODULE_NAMES[e["module"]]}',
                f'Hello {e["client_name"]},\n\n{name} is reminding you to complete your outstanding '
                f'{MODULE_NAMES[e["module"]]} questionnaire.\n'
                f'Expected submission: {e["due_date"]}.\n\nSecure workspace link: {link}',
                company=name,
            )
            smtp_send(msg)
            db.execute('UPDATE module_reminder_log SET status=? WHERE task_id=? AND module=? AND day=?',
                       ('sent',e['task_id'],e['module'],now.date().isoformat()))
            tally['sent']+=1
        except Exception as exc:
            current_app.logger.exception('Module reminder failure for %s %s',e['task_id'],e['module'])
            db.execute('''UPDATE module_reminder_log SET status=?,error=?
                          WHERE task_id=? AND module=? AND day=?''',
                       ('failed',str(exc)[:450],e['task_id'],e['module'],now.date().isoformat()))
            tally['failed']+=1
        db.commit()
    return tally


def register_modular(app):
    resource=Path(__file__).resolve().parent / 'resources' / 'car_questionnaire.json'
    with resource.open(encoding='utf-8') as f:
        app.config['CAR_QUESTIONNAIRE']=json.load(f)
    with app.app_context():
        db=get_db()
        db.executescript(SCHEMA)
        # Existing records are Technical Audit assignments. Do not alter tokens/answers.
        db.execute('''INSERT OR IGNORE INTO workspace_modules
                      (task_id,module,status,due_date,assigned_at,submitted_at,
                       reminders_enabled,email_status,email_error)
                      SELECT id,'technical',status,due_date,created_at,submitted_at,
                             reminders_enabled,email_status,email_error
                      FROM tasks WHERE NOT EXISTS(
                        SELECT 1 FROM workspace_modules w WHERE w.task_id=tasks.id)''')
        db.commit()

    @app.context_processor
    def module_helpers():
        unread=0
        if request.path.startswith('/c/') and (request.view_args or {}).get('token'):
            try:
                tid=get_task_for_token(request.view_args['token'])['id']
                unread=get_db().execute('''SELECT COUNT(*) AS n FROM workspace_notifications
                  WHERE task_id=? AND read_at IS NULL''',(tid,)).fetchone()['n']
            except Exception:
                unread=0
        return {'module_names':MODULE_NAMES,'client_unread':unread}

    # Keep client OTP validation of ALL /c/ paths. Enforce module assignment for
    # legacy technical endpoints without allowing technical-only views on CAR-only links.
    technical_endpoints={'client_instructions','client_form','client_review','client_submitted',
                         'api_save','api_upload','api_delete_attachment','api_submit'}
    @app.before_request
    def restrict_unassigned_technical():
        if request.endpoint in technical_endpoints:
            token=(request.view_args or {}).get('token')
            if token:
                _client(token,TECH)
        if request.endpoint in {'admin_download','admin_resend','admin_reopen_task','admin_reopen_notify','admin_reopen_archive'}:
            tid=(request.view_args or {}).get('task_id')
            if tid is not None:
                _row(tid,TECH)

    # Give Technical Audit its own submission recipient and preserve the existing
    # legacy status fields, generated Excel, evidence ZIP, and email retry behavior.
    def technical_notify(task,xlsx,zipdata):
        msg=_message(f'NDPA Technical Audit submitted - {task["organization"][:75]}',
                     _addressable_recipient(TECH),
                     f"Technical Audit questionnaire submitted by {task['organization']}.\n"
                     f"Contact: {task['client_name']} <{task['client_email']}>\nWorkspace #{task['id']}")
        msg.add_attachment(xlsx,maintype='application',
                           subtype='vnd.openxmlformats-officedocument.spreadsheetml.sheet',
                           filename=f'Technical_Audit_{task["id"]}.xlsx')
        msg.add_attachment(zipdata,maintype='application',subtype='zip',
                           filename=f'Technical_Evidence_{task["id"]}.zip')
        smtp_send(msg)
    views.notify_submission=technical_notify

    original_client_home=app.view_functions['client_home']
    @app.get('/c/<token>/technical')
    def client_technical_home(token):
        _client(token,TECH)
        return original_client_home(token)

    def workspace_home(token):
        t=_client(token)
        modules=[]
        for m in _rows(t['id']):
            d=dict(m);d['name']=MODULE_NAMES[m['module']];d['label']=_due_status(m)
            d['progress']=_module_progress(t['id'],m['module'])
            modules.append(d)
        notices=get_db().execute('''SELECT * FROM workspace_notifications WHERE task_id=?
                                    AND read_at IS NULL ORDER BY id DESC''',(t['id'],)).fetchall()
        return render_template('workspace_home.html',task=t,token=token,modules=modules,notices=notices)
    app.view_functions['client_home']=workspace_home

    @app.post('/c/<token>/notifications/<int:note_id>/read')
    def client_notification_read(token,note_id):
        csrf_check()
        t=_client(token)
        get_db().execute('UPDATE workspace_notifications SET read_at=? WHERE id=? AND task_id=?',
                         (utcnow(),note_id,t['id']))
        get_db().commit()
        return redirect(url_for('client_home',token=token))

    original_create=app.view_functions['admin_new_task']
    @admin_required
    def create_workspace():
        if request.method!='POST':
            return render_template('workspace_new.html')
        csrf_check()
        selected=set(request.form.getlist('modules'))
        if not selected or not selected.issubset(MODULE_NAMES):
            flash('Choose at least one valid questionnaire.','error')
            return render_template('workspace_new.html'),400
        org=views.single_line(request.form.get('organization'),180)
        person=views.single_line(request.form.get('client_name'),150)
        email=(request.form.get('client_email') or '').strip()[:250]
        role=views.single_line(request.form.get('contact_role'),140)
        due_tech=request.form.get('technical_due_date','').strip()
        due_car=request.form.get('car_due_date','').strip()
        if (not org or not person or not re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+',email)
            or (TECH in selected and not _valid_due(due_tech))
            or (CAR in selected and not _valid_due(due_car))):
            flash('Enter valid contact details and a deadline for each selected questionnaire.','error')
            return render_template('workspace_new.html'),400
        now=utcnow();token=new_link_token();db=get_db()
        default_due=due_tech if TECH in selected else due_car
        cur=db.execute('''INSERT INTO tasks(organization,client_name,client_email,contact_role,
                          token_hash,encrypted_token,created_at,updated_at,due_date)
                          VALUES(?,?,?,?,?,?,?,?,?)''',
                       (org,person,email,role,token_hash(token),encrypt(token),now,now,default_due))
        tid=cur.lastrowid
        if TECH in selected:
            db.execute('INSERT INTO task_custom_questions(task_id,question_id) SELECT ?,id FROM custom_questions',(tid,))
        for mod in selected:
            _register_module(tid,mod,due_tech if mod==TECH else due_car,now)
        db.commit()
        if request.form.get('send_invitation')=='yes':
            try:
                _send_invitation(_task(tid),selected)
                flash('Client workspace created; invitation sent.','success')
            except Exception:
                current_app.logger.exception('Client workspace invitation failed for %s',tid)
                flash('Workspace created but invitation email failed. Copy the link manually.','error')
        else:
            flash('Client workspace created. Copy or email the secure link.','success')
        return redirect(url_for('admin_task',task_id=tid))
    app.view_functions['admin_new_task']=create_workspace

    original_admin_task=app.view_functions['admin_task']
    @app.get('/admin/tasks/<int:task_id>/technical')
    @admin_required
    def admin_technical_task(task_id):
        _row(task_id,TECH)
        return original_admin_task(task_id)

    @admin_required
    def admin_workspace(task_id):
        t=_task(task_id)
        modules=[]
        for row in _rows(task_id):
            d=dict(row);d['label']=_due_status(row)
            d['name']=MODULE_NAMES[row['module']]
            d['progress']=_module_progress(task_id,row['module'])
            modules.append(d)
        from .views import public_link
        revisions=get_db().execute('SELECT * FROM car_revisions WHERE task_id=? ORDER BY id DESC',(task_id,)).fetchall()
        return render_template('admin_workspace.html',task=t,link=public_link(t),modules=modules,revisions=revisions)
    app.view_functions['admin_task']=admin_workspace

    @admin_required
    def admin_workspace_list():
        db=get_db()
        tasks=db.execute('SELECT * FROM tasks WHERE deleted_at IS NULL ORDER BY id DESC').fetchall()
        result=[]
        for t in tasks:
            mods=[]
            for r in _rows(t['id']):
                d=dict(r);d['label']=_due_status(r);d['name']=MODULE_NAMES[r['module']]
                d['progress']=_module_progress(t['id'],r['module'])
                mods.append(d)
            complete=_all_submitted(t['id'])
            overall=('Submitted' if complete else
                     'Overdue' if any(x['label']=='Overdue' for x in mods) else 'On Going')
            result.append({'task':t,'modules':mods,'complete':complete,'overall':overall})
        return render_template('admin_workspaces.html',workspaces=result)
    app.view_functions['admin_dashboard']=admin_workspace_list

    # Preserve audit-register export, but include one row per assigned module
    # with its own status, assignment date, deadline and submission date.
    from .portal_updates import audit_export_bytes
    @admin_required
    def export_modular_audits():
        records=[]
        for t in get_db().execute('SELECT * FROM tasks WHERE deleted_at IS NULL ORDER BY id DESC'):
            for m in _rows(t['id']):
                entry=dict(t)
                entry['organization']=t['organization']+' | '+MODULE_NAMES[m['module']]
                entry['status']=m['status']
                entry['due_date']=m['due_date']
                entry['created_at']=m['assigned_at']
                entry['submitted_at']=m['submitted_at']
                entry['reminders_enabled']=m['reminders_enabled']
                records.append(entry)
        blob=audit_export_bytes(records)
        return send_file(io.BytesIO(blob),as_attachment=True,
                         mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
                         download_name='NDPA_Modular_Audit_Register_'+_now_lagos().date().isoformat()+'.xlsx')
    app.view_functions['admin_export_audits']=export_modular_audits

    @app.post('/admin/tasks/<int:task_id>/modules')
    @admin_required
    def admin_workspace_modules(task_id):
        csrf_check();t=_task(task_id)
        selected=set(request.form.getlist('modules'))
        missing=selected-set(m['module'] for m in _rows(task_id))
        if not missing or not missing.issubset(MODULE_NAMES):
            flash('Select a questionnaire not yet assigned.','error')
            return redirect(url_for('admin_task',task_id=task_id))
        dates={m:request.form.get(m+'_due_date','').strip() for m in missing}
        if any(not _valid_due(x) for x in dates.values()):
            flash('Set a valid deadline for each added questionnaire.','error')
            return redirect(url_for('admin_task',task_id=task_id))
        db=get_db();now=utcnow()
        for m in missing:
            _register_module(task_id,m,dates[m],now)
            if m==TECH:
                db.execute('INSERT OR IGNORE INTO task_custom_questions(task_id,question_id) SELECT ?,id FROM custom_questions',(task_id,))
                # If workspace originated as CAR-only, its legacy task was a draft.
                # Reopening or importing a technical module should preserve it as draft.
        db.commit()
        if request.form.get('notify_client')=='on':
            if 'revoked_at' in t.keys() and t['revoked_at']:
                flash('Questionnaire added, but the client link is revoked. Generate a replacement before emailing.','error')
            else:
                try:
                    _send_invitation(t,missing)
                    flash('Questionnaire added and client notified.','success')
                except Exception:
                    current_app.logger.exception('Failed new-module notification')
                    flash('Questionnaire added, but the email notification failed.','error')
        else:
            flash('Questionnaire added. A notification will appear on the client dashboard.','success')
        return redirect(url_for('admin_task',task_id=task_id))

    @app.route('/admin/settings/modules',methods=['GET','POST'])
    @admin_required
    def admin_module_settings():
        if request.method=='POST':
            csrf_check()
            values={k:(request.form.get(k) or '').strip() for k in ('technical_notification_email','car_notification_email')}
            if any(not re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+',v) for v in values.values()):
                flash('Provide valid recipients for both modules.','error')
            else:
                set_settings(values)
                flash('Module submission email recipients saved.','success')
                return redirect(url_for('admin_module_settings'))
        return render_template('admin_module_settings.html',
                               tech_recipient=_addressable_recipient(TECH),
                               car_recipient=_addressable_recipient(CAR))

    @app.post('/admin/tasks/<int:task_id>/module/<module>/due')
    @admin_required
    def admin_module_due(task_id,module):
        csrf_check();_task(task_id);m=_row(task_id,module)
        due=request.form.get('due_date','').strip()
        if m['status']=='submitted' or not _valid_due(due):
            flash('Choose a valid deadline for an open questionnaire.','error')
        else:
            db=get_db()
            db.execute('UPDATE workspace_modules SET due_date=? WHERE task_id=? AND module=?',(due,task_id,module))
            if module==TECH:
                db.execute('UPDATE tasks SET due_date=? WHERE id=?',(due,task_id))
            db.commit()
            flash('Questionnaire deadline updated.','success')
        return redirect(url_for('admin_task',task_id=task_id))

    @app.post('/admin/tasks/<int:task_id>/module/<module>/reminders')
    @admin_required
    def admin_module_reminders(task_id,module):
        csrf_check();_task(task_id);m=_row(task_id,module)
        db=get_db()
        if m['status']=='submitted':
            flash('Submitted questionnaires do not receive reminders.','error')
        else:
            new=0 if m['reminders_enabled'] else 1
            db.execute('UPDATE workspace_modules SET reminders_enabled=? WHERE task_id=? AND module=?',(new,task_id,module))
            if module==TECH:
                db.execute('UPDATE tasks SET reminders_enabled=? WHERE id=?',(new,task_id))
            db.commit()
            flash('Reminder preference updated.','success')
        return redirect(url_for('admin_task',task_id=task_id))

    # Prevent a legacy technical submit from affecting CAR; synchronize its
    # independent status after the existing Excel/evidence submission path.
    original_submit=app.view_functions['api_submit']
    def tech_submit(token):
        t=_client(token,TECH)
        response=original_submit(token)
        _legacy_sync(t['id'])
        return response
    app.view_functions['api_submit']=tech_submit

    original_tech_reopen=app.view_functions.get('admin_reopen_task')
    if original_tech_reopen:
        @admin_required
        def tech_reopen(task_id):
            _row(task_id,TECH)
            old_status=_task(task_id)['status']
            response=original_tech_reopen(task_id)
            _legacy_sync(task_id)
            t=_task(task_id)
            if old_status=='submitted' and t['status']=='draft':
                db=get_db()
                db.execute('UPDATE workspace_modules SET last_reopened_at=?,correction_note=? WHERE task_id=? AND module=?',
                           (utcnow(),request.form.get('reason','')[:1200],task_id,TECH))
                db.commit()
            return response
        app.view_functions['admin_reopen_task']=tech_reopen

    original_tech_due=app.view_functions.get('admin_update_due_date')
    if original_tech_due:
        def sync_tech_due(task_id):
            response=original_tech_due(task_id)
            _legacy_sync(task_id)
            return response
        app.view_functions['admin_update_due_date']=sync_tech_due

    original_tech_toggle=app.view_functions.get('admin_toggle_reminders')
    if original_tech_toggle:
        def sync_tech_toggle(task_id):
            response=original_tech_toggle(task_id)
            _legacy_sync(task_id)
            return response
        app.view_functions['admin_toggle_reminders']=sync_tech_toggle

    # Export, submission, revision, and client-only CAR routes follow.
    @app.get('/c/<token>/car')
    def client_car_home(token):
        t=_client(token,CAR)
        m=_row(t['id'],CAR)
        p=car_progress(t['id'])
        return render_template('client_car_home.html',task=t,token=token,module=m,
                               progress=p,label=_due_status(m))

    @app.route('/c/<token>/car/<part>',methods=['GET','POST'])
    def client_car_part(token,part):
        t=_client(token,CAR)
        m=_row(t['id'],CAR)
        section=next((s for s in _car_data()['sections'] if s['key']==part),None)
        if section is None:
            abort(404)
        if m['status']=='submitted':
            return redirect(url_for('client_car_review',token=token))
        if request.method=='POST':
            csrf_check()
            values=request.get_json(silent=True)
            if not isinstance(values,dict) or not isinstance(values.get('answers'),dict):
                return jsonify(error='Invalid answer data.'),400
            questions={q['id']:q for q in section['questions']}
            answers=values['answers']
            if len(answers)>2*len(questions):
                return jsonify(error='Too many answers.'),400
            # Validate the complete batch before making any database changes.
            clean={}
            for qid,v in answers.items():
                if qid.endswith('__detail'):
                    parent=qid[:-8]
                    if (parent not in questions or 'detail' not in questions[parent]
                            or not isinstance(v,str) or len(v)>180):
                        return jsonify(error='Invalid additional detail.'),400
                elif '__fact__' in qid:
                    parent,index=qid.rsplit('__fact__',1)
                    if (parent not in questions or not index.isdecimal()
                            or int(index) not in questions[parent].get('fact_options',[])
                            or not isinstance(v,str) or len(v)>120):
                        return jsonify(error='Invalid factual value.'),400
                elif qid not in questions or not (_car_validate(questions[qid],v) or v in ('',None,[])):
                    return jsonify(error='Invalid answer for '+qid),400
                clean[qid]=v
            db=get_db()
            for qid,v in clean.items():
                if v in ('',None,[]):
                    db.execute('DELETE FROM car_answers WHERE task_id=? AND question_id=?',(t['id'],qid))
                else:
                    db.execute('''INSERT INTO car_answers(task_id,question_id,answer_json,updated_at)
                                  VALUES(?,?,?,?) ON CONFLICT(task_id,question_id) DO UPDATE SET
                                  answer_json=excluded.answer_json,updated_at=excluded.updated_at''',
                               (t['id'],qid,json.dumps(v,ensure_ascii=False),utcnow()))
            db.commit()
            return jsonify(ok=True,progress=car_progress(t['id']))
        return render_template('client_car_part.html',task=t,token=token,module=m,
                               section=section,sections=_car_data()['sections'],
                               answers=_car_answers(t['id']),countries=_car_data()['countries'],
                               progress=car_progress(t['id']),profile=_car_profile(t['id']))

    @app.post('/c/<token>/car/profile')
    def client_car_profile(token):
        csrf_check();t=_client(token,CAR)
        if _row(t['id'],CAR)['status']=='submitted':
            return jsonify(error='Submitted questionnaire is read-only.'),409
        body=request.get_json(silent=True)
        if not isinstance(body,dict) or not isinstance(body.get('fields'),dict):
            return jsonify(error='Invalid profile data.'),400
        allowed={f['id']:f for f in _car_data()['profile_fields']}
        clean={}
        for k,v in body['fields'].items():
            if k not in allowed or not isinstance(v,str) or len(v)>300:
                return jsonify(error='Invalid organization detail.'),400
            if allowed[k]['type']=='number' and v and (not v.isdecimal() or len(v)>12):
                return jsonify(error='Please use a valid nonnegative number.'),400
            if allowed[k]['type']=='email' and v and not re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+',v):
                return jsonify(error='Invalid contact email.'),400
            clean[k]=v.strip()
        db=get_db()
        for k,v in clean.items():
            db.execute('''INSERT INTO car_profile(task_id,field_id,field_value) VALUES(?,?,?)
                          ON CONFLICT(task_id,field_id) DO UPDATE SET field_value=excluded.field_value''',(t['id'],k,v))
        db.commit()
        return jsonify(ok=True)

    @app.get('/c/<token>/car/review')
    def client_car_review(token):
        t=_client(token,CAR);m=_row(t['id'],CAR)
        return render_template('client_car_review.html',task=t,token=token,module=m,
                               sections=_car_data()['sections'],answers=_car_answers(t['id']),
                               profile=_car_profile(t['id']),progress=car_progress(t['id']),
                               label=_due_status(m))

    @app.post('/c/<token>/car/submit')
    def client_car_submit(token):
        csrf_check();t=_client(token,CAR)
        if _row(t['id'],CAR)['status']=='submitted':
            flash('CAR has already been submitted.','error')
            return redirect(url_for('client_car_review',token=token))
        progress=car_progress(t['id'])
        current_answers=_car_answers(t['id'])
        missing_facts=[q['detail']['label'] for sec in _car_data()['sections']
                       for q in sec['questions'] if q.get('detail')
                       and current_answers.get(q['id'])==q['detail']['when']
                       and not current_answers.get(q['id']+'__detail')]
        if missing_facts:
            flash('Please supply: '+', '.join(missing_facts), 'error')
            return redirect(url_for('client_car_review',token=token))
        if progress['total']!=progress['answered'] or not progress['total']:
            flash(f'Please complete the {progress["total"]-progress["answered"]} unanswered CAR items.','error')
            return redirect(url_for('client_car_review',token=token))
        if session.get('car_reviewed_task') != t['id']:
            flash('Review your CAR responses before final submission.','error')
            return redirect(url_for('client_car_review',token=token))
        db=get_db();now=utcnow()
        result=db.execute('''UPDATE workspace_modules SET status='submitted',submitted_at=?,
                             email_status='pending',correction_note='',last_reopened_at=NULL
                             WHERE task_id=? AND module='car' AND status='draft' ''',
                          (now,t['id']))
        db.commit()
        if result.rowcount:
            _attempt_delivery(t,CAR)
        session.pop('car_reviewed_task',None)
        flash('CAR questionnaire submitted successfully.','success')
        return redirect(url_for('client_car_review',token=token))

    @app.before_request
    def car_review_mark():
        if request.endpoint=='client_car_review' and request.method=='GET':
            token=(request.view_args or {}).get('token')
            if token:
                t=_client(token,CAR)
                session['car_reviewed_task']=t['id']

    @app.get('/admin/tasks/<int:task_id>/car/export/<kind>')
    @admin_required
    def admin_car_export(task_id,kind):
        t=_task(task_id);m=_row(task_id,CAR)
        if m['status']!='submitted':
            abort(403)
        if kind not in ('word','pdf'):
            abort(404)
        blob= (car_document_bytes(t,_car_data(),_car_answers(task_id),_car_profile(task_id),m['submitted_at'])
               if kind=='word' else
               car_pdf_bytes(t,_car_data(),_car_answers(task_id),_car_profile(task_id),m['submitted_at']))
        return send_file(io.BytesIO(blob),as_attachment=True,
                         mimetype=('application/vnd.openxmlformats-officedocument.wordprocessingml.document' if kind=='word' else 'application/pdf'),
                         download_name=f'CAR_{task_id}.{ "docx" if kind=="word" else "pdf"}')

    @app.post('/admin/tasks/<int:task_id>/car/resend')
    @admin_required
    def admin_car_resend(task_id):
        csrf_check();t=_task(task_id)
        if _row(task_id,CAR)['status']!='submitted':
            abort(403)
        ok,error=_attempt_delivery(t,CAR)
        flash('CAR documents emailed.' if ok else 'CAR email failed: '+error[:160],
              'success' if ok else 'error')
        return redirect(url_for('admin_task',task_id=task_id))

    @app.post('/admin/tasks/<int:task_id>/car/reopen')
    @admin_required
    def admin_car_reopen(task_id):
        csrf_check();t=_task(task_id);m=_row(task_id,CAR)
        if m['status']!='submitted':
            flash('Only submitted CAR questionnaires may be reopened.','error')
            return redirect(url_for('admin_task',task_id=task_id))
        reason=request.form.get('reason','').strip()[:1200]
        due=request.form.get('due_date','').strip()
        if len(reason)<3 or not _valid_due(due) or due<_now_lagos().date().isoformat():
            flash('Provide correction instructions and a future or current Lagos deadline.','error')
            return redirect(url_for('admin_task',task_id=task_id))
        # Archive the completed Word/PDF BEFORE reopening. Nothing in Technical is touched.
        previous=dict(m)
        word=car_document_bytes(t,_car_data(),_car_answers(task_id),_car_profile(task_id),m['submitted_at'])
        pdf=car_pdf_bytes(t,_car_data(),_car_answers(task_id),_car_profile(task_id),m['submitted_at'])
        db=get_db()
        n=db.execute('SELECT COALESCE(MAX(revision),0)+1 AS rev FROM car_revisions WHERE task_id=?',(task_id,)).fetchone()['rev']
        folder=Path(current_app.config['DATABASE']).parent / 'archives' / 'car' / str(task_id)
        folder.mkdir(parents=True,exist_ok=True,mode=0o700)
        pword=folder/f'CAR_revision_{n}.docx';ppdf=folder/f'CAR_revision_{n}.pdf'
        if pword.exists() or ppdf.exists():
            abort(409)
        pword.write_bytes(word);ppdf.write_bytes(pdf)
        pword.chmod(0o600);ppdf.chmod(0o600)
        now=utcnow()
        db.execute('''INSERT INTO car_revisions(task_id,revision,submitted_at,reopened_at,
                      correction_note,word_file,pdf_file) VALUES(?,?,?,?,?,?,?)''',
                   (task_id,n,m['submitted_at'],now,reason,str(pword),str(ppdf)))
        db.execute('''UPDATE workspace_modules SET status='draft',submitted_at=NULL,
                      due_date=?,correction_note=?,last_reopened_at=?,reminders_enabled=0,
                      email_status='not_sent',email_error=''
                      WHERE task_id=? AND module='car' AND status='submitted' ''',
                   (due,reason,now,task_id))
        db.execute('''INSERT INTO workspace_notifications(task_id,module,message,created_at)
                      VALUES(?,?,?,?)''',(task_id,CAR,'CAR has been reopened for corrections: '+reason,now))
        db.commit()
        if request.form.get('notify_client')=='on':
            if 'revoked_at' in t.keys() and t['revoked_at']:
                flash('CAR reopened, but the link was revoked. Generate a replacement before notifying the client.','error')
            else:
                try:
                    _send_car_correction(t,reason,due)
                    flash('CAR reopened; correction instructions emailed to the client.','success')
                except Exception:
                    current_app.logger.exception('CAR reopen notification failure')
                    flash('CAR reopened, but email notification failed.','error')
        else:
            flash('CAR reopened for corrections. Technical Audit remains unchanged.','success')
        return redirect(url_for('admin_task',task_id=task_id))

    @app.get('/admin/tasks/<int:task_id>/car/revision/<int:revision>/<kind>')
    @admin_required
    def admin_car_revision(task_id,revision,kind):
        _task(task_id)
        if kind not in ('word','pdf'):
            abort(404)
        if _row(task_id,CAR)['status']!='submitted':
            abort(403)
        row=get_db().execute('SELECT * FROM car_revisions WHERE task_id=? AND revision=?',(task_id,revision)).fetchone()
        if not row:
            abort(404)
        f=Path(row['word_file'] if kind=='word' else row['pdf_file'])
        if not f.is_file():
            abort(404)
        return send_file(f,as_attachment=True,download_name=f'CAR_{task_id}_revision_{revision}.{ "docx" if kind=="word" else "pdf"}')

    # When Deleted Items is permanently purged, remove CAR revision files too.
    # The existing security module already removes legacy Technical evidence.
    from shutil import rmtree
    def cleanup_car_files(task_id):
        if get_db().execute('SELECT 1 FROM tasks WHERE id=?',(task_id,)).fetchone():
            return
        target=Path(current_app.config['DATABASE']).parent/'archives'/'car'/str(task_id)
        if target.is_symlink():
            current_app.logger.error('Unsafe symlink at CAR archive path: %s',target)
        elif target.is_dir():
            try:
                rmtree(target)
            except OSError:
                current_app.logger.exception('CAR archive cleanup failed for %s',task_id)

    old_single_purge=app.view_functions.get('admin_permanent_delete')
    if old_single_purge:
        @admin_required
        def purge_car_aware(task_id):
            result=old_single_purge(task_id)
            cleanup_car_files(task_id)
            return result
        app.view_functions['admin_permanent_delete']=purge_car_aware

    old_bulk_purge=app.view_functions.get('admin_bulk_permanent_delete')
    if old_bulk_purge:
        @admin_required
        def bulk_purge_car_aware():
            selected=[int(x) for x in request.form.getlist('task_ids')
                      if x.isascii() and x.isdecimal() and 0<int(x)<=1000000000]
            result=old_bulk_purge()
            for tid in selected:
                cleanup_car_files(tid)
            return result
        app.view_functions['admin_bulk_permanent_delete']=bulk_purge_car_aware

    # Replace the legacy per-workspace reminder command with module-aware dispatch.
    from . import mailer
    mailer.send_daily_reminders=send_modular_reminders

    # Current Link Security checks are workspace-wide; only all submitted modules
    # should trigger the 72-hour reminder/revocation flow.
    try:
        from . import client_security
        client_security.due_for_revocation=_due_to_revoke
        client_security.revocation_pending=lambda: [r for r in get_db().execute('SELECT * FROM tasks WHERE deleted_at IS NULL AND revoked_at IS NULL') if _due_to_revoke(r)]
        original_link_security=app.view_functions.get('admin_link_security')
        if original_link_security:
            @admin_required
            def admin_module_link_security():
                items=[]
                for record in get_db().execute('SELECT * FROM tasks WHERE deleted_at IS NULL ORDER BY id DESC'):
                    item=dict(record)
                    finished=_all_submitted(record['id'])
                    item['status']='submitted' if finished else 'draft'
                    if finished:
                        dates=[m['submitted_at'] for m in _rows(record['id']) if m['submitted_at']]
                        item['submitted_at']=max(dates) if dates else None
                    else:
                        item['submitted_at']=None
                    items.append(item)
                return render_template('admin_link_security.html',tasks=items,
                                       due_for_revocation=_due_to_revoke)
            app.view_functions['admin_link_security']=admin_module_link_security

        original_rotate=app.view_functions.get('admin_rotate_link')
        if original_rotate:
            @admin_required
            def rotate_workspace_link(task_id):
                csrf_check();t=_task(task_id)
                if not t['revoked_at'] or _all_submitted(task_id):
                    flash('The workspace must have an unfinished module and a revoked link.','error')
                    return redirect(url_for('admin_link_security'))
                fresh=new_link_token();db=get_db()
                db.execute('UPDATE tasks SET token_hash=?,encrypted_token=?,revoked_at=NULL WHERE id=?',
                           (token_hash(fresh),encrypt(fresh),task_id))
                db.execute('DELETE FROM client_otp WHERE task_id=?',(task_id,))
                db.commit()
                flash('A new private link was generated. The old link remains invalid.','success')
                return redirect(url_for('admin_task',task_id=task_id))
            app.view_functions['admin_rotate_link']=rotate_workspace_link

        old_revoke=app.view_functions.get('admin_revoke_link')
        if old_revoke:
            @admin_required
            def revoke_workspace_link(task_id):
                csrf_check();t=_task(task_id)
                if not _all_submitted(task_id) or t['revoked_at']:
                    flash('A link can be revoked after every assigned questionnaire has been submitted.','error')
                else:
                    db=get_db()
                    db.execute('UPDATE tasks SET revoked_at=? WHERE id=?',(utcnow(),task_id))
                    db.execute('DELETE FROM client_otp WHERE task_id=?',(task_id,))
                    db.commit()
                    flash('Client workspace link revoked.','success')
                return redirect(url_for('admin_link_security'))
            app.view_functions['admin_revoke_link']=revoke_workspace_link
    except ImportError:
        current_app.logger.warning('Optional client security module not installed; install OTP module before production use.')
