# Project author: Oluwamayowa

"""Modular portal UI changes and versioned questionnaire template editing.

This registers AFTER register_modular(app). Existing issued questionnaires retain
questionnaire snapshots. The existing client OTP and administrator 2FA are untouched.
"""
import copy
import io
import json
import re
import secrets
import zipfile
from datetime import datetime
from xml.etree import ElementTree as ET

from flask import (
    abort, current_app, flash, g, has_request_context, redirect,
    render_template, request, url_for,
)
from .db import get_db, setting, set_settings, utcnow
from .security import (
    admin_required, csrf_check, encrypt, get_task_for_token,
    new_link_token, token_hash,
)
from . import modular, questionnaires, views
from . import excel as excel_tools

SCHEMA = """
CREATE TABLE IF NOT EXISTS ndpa_question_catalogs (
    module TEXT PRIMARY KEY CHECK(module IN ('technical','car')),
    definition_json TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS ndpa_retired_custom_questions (
    question_id TEXT PRIMARY KEY REFERENCES custom_questions(id)
);
CREATE TABLE IF NOT EXISTS ndpa_question_snapshots (
    task_id INTEGER NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    module TEXT NOT NULL CHECK(module IN ('technical','car')),
    definition_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (task_id, module)
);
"""


def _catalog(module):
    row = get_db().execute(
        'SELECT definition_json FROM ndpa_question_catalogs WHERE module=?',
        (module,),
    ).fetchone()
    return json.loads(row['definition_json'])


def _save_catalog(module, content):
    db = get_db()
    db.execute(
        'UPDATE ndpa_question_catalogs SET definition_json=?, updated_at=? WHERE module=?',
        (json.dumps(content, ensure_ascii=False), utcnow(), module),
    )
    db.commit()


def _snapshot(module, task_id):
    row = get_db().execute(
        'SELECT definition_json FROM ndpa_question_snapshots WHERE module=? AND task_id=?',
        (module, task_id),
    ).fetchone()
    return json.loads(row['definition_json']) if row else None


def _save_snapshot(module, task_id):
    db = get_db()
    db.execute('''INSERT OR IGNORE INTO ndpa_question_snapshots
        (task_id,module,definition_json,created_at) VALUES (?,?,?,?)''',
        (task_id, module, json.dumps(_catalog(module), ensure_ascii=False), utcnow()))
    db.commit()


def _request_task_id():
    explicit = getattr(g, 'questionnaire_task_id', None)
    if explicit is not None:
        return explicit
    if not has_request_context():
        return None
    values = request.view_args or {}
    if values.get('task_id') is not None:
        return values['task_id']
    if values.get('token'):
        return get_task_for_token(values['token'])['id']
    return None


def _date_valid(value):
    try:
        return datetime.strptime(value, '%Y-%m-%d').strftime('%Y-%m-%d') == value
    except (TypeError, ValueError):
        return False


def _question_groups(content):
    return [(sheet['key'], group) for sheet in content['sheets'] for group in sheet['groups']]


def register_ui_refinements(app):
    # Initialize from the exact template currently in use, not a fabricated one.
    with app.app_context():
        db = get_db()
        db.executescript(SCHEMA)
        originals = {
            'technical': app.config['QUESTIONNAIRE'],
            'car': app.config['CAR_QUESTIONNAIRE'],
        }
        for module, source in originals.items():
            db.execute('''INSERT OR IGNORE INTO ndpa_question_catalogs
                 (module, definition_json, updated_at) VALUES (?,?,?)''',
                (module, json.dumps(source, ensure_ascii=False), utcnow()))
        # Existing client assignments keep their old question definitions.
        for row in db.execute('SELECT task_id,module FROM workspace_modules').fetchall():
            db.execute('''INSERT OR IGNORE INTO ndpa_question_snapshots
                (task_id,module,definition_json,created_at) VALUES (?,?,?,?)''',
                (row['task_id'], row['module'],
                 json.dumps(originals[row['module']], ensure_ascii=False), utcnow()))
        db.commit()

    # Resolve CAR template at request/assignment level without mutating shared
    # app.config (safe for the existing threaded Gunicorn configuration).
    def assigned_car_definition():
        task_id = _request_task_id()
        if task_id is not None:
            stored = _snapshot('car', task_id)
            if stored is not None:
                return stored
        return _catalog('car')

    modular._car_data = assigned_car_definition
    legacy_car_progress = modular.car_progress

    def stable_car_progress(task_id):
        previous = getattr(g, 'questionnaire_task_id', None)
        g.questionnaire_task_id = task_id
        try:
            return legacy_car_progress(task_id)
        finally:
            g.questionnaire_task_id = previous

    modular.car_progress = stable_car_progress

    # A module added later receives the template version current at assignment
    # time; it doesn't inherit changes made after its assignment.
    original_register_module = modular._register_module

    def register_and_snapshot(task_id, module, due, now, notify=False):
        created = original_register_module(task_id, module, due, now, notify)
        if created:
            _save_snapshot(module, task_id)
            if module == 'technical':
                db = get_db()
                db.execute("""DELETE FROM task_custom_questions WHERE task_id=?
                    AND question_id IN (SELECT question_id FROM ndpa_retired_custom_questions)""",
                    (task_id,))
                db.commit()
        return created

    modular._register_module = register_and_snapshot

    # Technical built-in question changes are versioned too. Keep additions
    # from the existing custom-question editor and its assignment table.
    original_assignment = questionnaires.assignment_questionnaire

    def technical_assignment(task):
        task_id = task['id']
        body = copy.deepcopy(_snapshot('technical', task_id) or _catalog('technical'))
        assembled = original_assignment(task)
        for sheet in assembled['sheets']:
            corresponding = next(s for s in body['sheets'] if s['key'] == sheet['key'])
            for group in sheet['groups']:
                customs = [q for q in group['questions'] if q.get('custom')]
                if not customs:
                    continue
                dest = next((x for x in corresponding['groups'] if x['name'] == group['name']), None)
                if dest is None:
                    dest = {'name': group['name'], 'questions': []}
                    corresponding['groups'].append(dest)
                existing_ids = {q['id'] for q in dest['questions']}
                dest['questions'].extend(copy.deepcopy(q) for q in customs if q['id'] not in existing_ids)
        return body

    questionnaires.assignment_questionnaire = technical_assignment
    views.assignment_questionnaire = technical_assignment

    # When a built-in Technical question was edited for a new assignment, the
    # answer spreadsheet must also contain its new text rather than the old
    # text from the original XLSX template. Older snapshots use old text.
    original_build_excel = views.build_excel
    source_questions = {
        q['id']: q for sh in app.config['QUESTIONNAIRE']['sheets']
        for group in sh['groups'] for q in group['questions']
    }

    def versioned_excel(task, responses, evidence, sheets):
        blob = original_build_excel(task, responses, evidence, sheets)
        changed = {}
        for sheet in sheets:
            for group in sheet['groups']:
                for q in group['questions']:
                    src = source_questions.get(q['id'])
                    if not src or q.get('custom') or not q.get('excel_row'):
                        continue
                    part = f'xl/worksheets/sheet{q["excel_sheet"]}.xml'
                    if q.get('question') != src.get('question'):
                        changed.setdefault(part, {})['C' + str(q['excel_row'])] = q['question']
                    if q.get('evidence') != src.get('evidence'):
                        changed.setdefault(part, {})['E' + str(q['excel_row'])] = q.get('evidence', '')
        if not changed:
            return blob
        result = io.BytesIO()
        with zipfile.ZipFile(io.BytesIO(blob)) as original, zipfile.ZipFile(result, 'w') as dest:
            for info in original.infolist():
                contents = original.read(info.filename)
                if info.filename in changed:
                    xml = ET.fromstring(contents)
                    for cell, value in changed[info.filename].items():
                        excel_tools.write_string(xml, cell, value)
                    contents = ET.tostring(xml, encoding='utf-8', xml_declaration=True)
                    # Same namespace retention required by the original exporter.
                    for prefix, uri in {
                        'x14ac': 'http://schemas.microsoft.com/office/spreadsheetml/2009/9/ac',
                        'xr': 'http://schemas.microsoft.com/office/spreadsheetml/2014/revision',
                        'xr2': 'http://schemas.microsoft.com/office/spreadsheetml/2015/revision2',
                        'xr3': 'http://schemas.microsoft.com/office/spreadsheetml/2016/revision3',
                    }.items():
                        if ('xmlns:' + prefix + '=').encode() not in contents:
                            contents = contents.replace(
                                b'<worksheet ',
                                (f'<worksheet xmlns:{prefix}="{uri}" ').encode(), 1,
                            )
                dest.writestr(info, contents)
        return result.getvalue()

    views.build_excel = versioned_excel

    # A single deadline is applied when issuing an initial workspace link.
    @admin_required
    def new_workspace_shared_deadline():
        if request.method == 'GET':
            return render_template('workspace_new.html')
        csrf_check()
        selected = set(request.form.getlist('modules'))
        if not selected or not selected.issubset(modular.MODULE_NAMES):
            flash('Select at least one questionnaire.', 'error')
            return render_template('workspace_new.html'), 400
        org = views.single_line(request.form.get('organization'), 180)
        person = views.single_line(request.form.get('client_name'), 150)
        email = (request.form.get('client_email') or '').strip()[:250]
        role = views.single_line(request.form.get('contact_role'), 140)
        due = (request.form.get('due_date') or '').strip()
        if (not org or not person or
            not re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+', email) or
            not _date_valid(due)):
            flash('Enter valid client details and one expected submission date.', 'error')
            return render_template('workspace_new.html'), 400
        now = utcnow()
        token = new_link_token()
        db = get_db()
        cursor = db.execute('''INSERT INTO tasks
            (organization, client_name, client_email, contact_role, token_hash,
             encrypted_token, created_at, updated_at, due_date)
             VALUES (?,?,?,?,?,?,?,?,?)''',
            (org, person, email, role, token_hash(token), encrypt(token), now, now, due))
        task_id = cursor.lastrowid
        if 'technical' in selected:
            db.execute('''INSERT INTO task_custom_questions(task_id, question_id)
                SELECT ?, id FROM custom_questions WHERE id NOT IN
                    (SELECT question_id FROM ndpa_retired_custom_questions)''', (task_id,))
        for mod in ('technical', 'car'):
            if mod in selected:
                register_and_snapshot(task_id, mod, due, now)
        db.commit()
        if request.form.get('send_invitation') == 'yes':
            try:
                modular._send_invitation(modular._task(task_id), selected)
                flash('Client workspace created and invitation sent.', 'success')
            except Exception:
                current_app.logger.exception('Workspace invitation email failed')
                flash('Workspace created, but invitation email failed. Copy the link manually.', 'error')
        else:
            flash('Client workspace created. Copy or email the existing link.', 'success')
        return redirect(url_for('admin_task', task_id=task_id))

    app.view_functions['admin_new_task'] = new_workspace_shared_deadline

    # Keep all module email preferences in the primary Settings page, while
    # supporting the old /admin/settings/modules URL for existing bookmarks.
    @admin_required
    def save_module_recipients():
        if request.method == 'GET':
            return redirect(url_for('admin_settings') + '#submission-emails')
        csrf_check()
        entries = {
            key: (request.form.get(key) or '').strip()
            for key in ('technical_notification_email', 'car_notification_email')
        }
        if any(not re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+', x) for x in entries.values()):
            flash('Enter a valid submission email recipient for each questionnaire.', 'error')
        else:
            set_settings(entries)
            flash('Questionnaire submission email recipients saved.', 'success')
        return redirect(url_for('admin_settings') + '#submission-emails')

    app.view_functions['admin_module_settings'] = save_module_recipients

    @app.context_processor
    def submission_email_settings():
        if request.endpoint == 'admin_settings':
            return {
                'module_technical_email': setting(
                    'technical_notification_email', setting('notification_email')),
                'module_car_email': setting('car_notification_email'),
            }
        return {}

    # The old Technical Questions page is retained at a dedicated URL.
    old_technical_editor = app.view_functions['admin_new_question']
    app.add_url_rule('/admin/questions/technical', endpoint='admin_technical_questions',
                     view_func=old_technical_editor, methods=['GET', 'POST'])

    @admin_required
    def questions_hub():
        return render_template('admin_questions_hub.html')

    app.view_functions['admin_new_question'] = questions_hub

    @app.route('/admin/questions/technical/template', methods=['GET', 'POST'])
    @admin_required
    def admin_technical_template():
        db = get_db()
        master = _catalog('technical')
        entries = [q for sheet in master['sheets'] for group in sheet['groups']
                   for q in group['questions'] if not q.get('custom')]
        selected_id = request.args.get('question_id', '')
        selected = next((q for q in entries if q['id'] == selected_id), None)
        if request.method == 'POST':
            csrf_check()
            selected_id = request.form.get('question_id', '')
            selected = next((q for q in entries if q['id'] == selected_id), None)
            text = (request.form.get('question') or '').strip()
            evidence = (request.form.get('evidence') or '').strip()
            if selected is None or not (3 <= len(text) <= 2400) or len(evidence) > 1800:
                flash('Select a question and provide valid text.', 'error')
            else:
                selected['question'] = text
                selected['evidence'] = evidence
                _save_catalog('technical', master)
                flash('Technical question updated for future assignments only.', 'success')
            return redirect(url_for('admin_technical_template', question_id=selected_id))
        custom = get_db().execute("""SELECT * FROM custom_questions WHERE id NOT IN
              (SELECT question_id FROM ndpa_retired_custom_questions) ORDER BY rowid DESC""").fetchall()
        return render_template('admin_technical_template.html',
                               questions=entries, selected=selected, custom=custom)

    @app.route('/admin/questions/technical/custom/<question_id>', methods=['GET', 'POST'])
    @admin_required
    def admin_technical_custom_edit(question_id):
        db = get_db()
        existing = db.execute("""SELECT * FROM custom_questions WHERE id=?
            AND id NOT IN (SELECT question_id FROM ndpa_retired_custom_questions)""",
            (question_id,)).fetchone()
        if existing is None:
            abort(404)
        if request.method == 'POST':
            csrf_check()
            title = (request.form.get('question') or '').strip()
            evidence = (request.form.get('evidence') or '').strip()
            if not 3 <= len(title) <= 2400 or len(evidence) > 1800:
                flash('Enter valid question text and evidence guidance.', 'error')
                return redirect(url_for('admin_technical_custom_edit', question_id=question_id))
            newer_id = 'X-' + secrets.token_hex(8).upper()
            db.execute("""INSERT INTO custom_questions
                (id,tab,group_name,question,evidence,created_at)
                VALUES (?,?,?,?,?,?)""",
                (newer_id, existing['tab'], existing['group_name'], title, evidence, utcnow()))
            db.execute('INSERT INTO ndpa_retired_custom_questions(question_id) VALUES(?)',
                       (question_id,))
            db.commit()
            flash('Revised Technical question saved for future assignments only.', 'success')
            return redirect(url_for('admin_technical_custom_edit', question_id=newer_id))
        return render_template('admin_technical_custom_edit.html', question=existing)

    @app.route('/admin/questions/car', methods=['GET', 'POST'])
    @admin_required
    def admin_car_questions():
        master = _catalog('car')
        sections = master['sections']
        entries = [q for section in sections for q in section['questions']]
        chosen_id = request.args.get('question_id', '')
        selected = next((q for q in entries if q['id'] == chosen_id), None)
        if request.method == 'POST':
            csrf_check()
            mode = request.form.get('action')
            question_id = request.form.get('question_id', '')
            part = request.form.get('part', '')
            prompt = (request.form.get('prompt') or '').strip()
            reference = (request.form.get('reference') or '').strip()
            kind = request.form.get('type', '')
            options = [x.strip() for x in request.form.get('options', '').splitlines() if x.strip()]
            section = next((s for s in sections if s['key'] == part), None)
            if (mode not in ('create', 'edit') or section is None
                    or not 3 <= len(prompt) <= 2400 or len(reference) > 240
                    or len(options) > 80 or any(len(x) > 1200 for x in options)
                    or len(options) != len(set(options))):
                flash('Check the section, question wording, reference and choices.', 'error')
                return redirect(url_for('admin_car_questions'))
            if mode == 'edit':
                question = next((q for q in entries if q['id'] == question_id), None)
                if question is None or question['type'] != kind or question not in section['questions']:
                    flash('Choose a valid existing question. The answer type cannot be changed.', 'error')
                    return redirect(url_for('admin_car_questions'))
            else:
                if kind not in ('yesno', 'single', 'multi', 'countries'):
                    flash('Choose a valid answer type.', 'error')
                    return redirect(url_for('admin_car_questions'))
                question = {'id': 'CAR-X-' + secrets.token_hex(6).upper(), 'type': kind}
                section['questions'].append(question)
            if kind in ('single', 'multi') and len(options) < 2:
                flash('Single-choice and multiple-choice questions require at least two choices.', 'error')
                return redirect(url_for('admin_car_questions'))
            question['prompt'] = prompt
            question['reference'] = reference
            if kind in ('single', 'multi'):
                old_options = list(question.get('options', []))
                question['options'] = options
                # Preserve conditional rules that reference the values of
                # choices in a previously existing question.
                if mode == 'edit':
                    for other in entries:
                        gate = other.get('gate')
                        if not gate or gate.get('id') != question['id']:
                            continue
                        gate['allowed'] = [
                            options[old_options.index(value)]
                            for value in gate.get('allowed', [])
                            if value in old_options and old_options.index(value) < len(options)
                        ]
                # Existing fact-option indices must remain inside the new option list.
                if 'fact_options' in question:
                    question['fact_options'] = [i for i in question['fact_options'] if i < len(options)]
            else:
                question.pop('options', None)
            _save_catalog('car', master)
            flash('CAR question saved for future assignments. Existing responses are unchanged.', 'success')
            return redirect(url_for('admin_car_questions', question_id=question['id']))
        return render_template('admin_car_questions.html',
                               sections=sections, questions=entries, selected=selected)
