# Project author: Oluwamayowa

"""Shared deadlines, workspace reminders and read-only module reviews.

Registers after modular and ui_refinements, and before user_management.
Existing authentication, OTP, email delivery and questionnaire storage remain
in their original modules.
"""
from datetime import date, datetime
import os
import re
from urllib.parse import quote
from functools import wraps
import secrets

from flask import abort, current_app, flash, redirect, render_template, request, session, url_for

from .db import get_db, setting, utcnow
from .branding import company_name
from . import mailer
from .security import admin_required, csrf_check, decrypt
from . import modular, ui_refinements


def _is_valid_date(value):
    if not isinstance(value, str):
        return False
    try:
        return date.fromisoformat(value).isoformat() == value
    except ValueError:
        return False


def _set_shared_deadline(task_id, due):
    """Update the workspace and both assigned module deadlines."""
    db = get_db()
    db.execute(
        'UPDATE tasks SET due_date=?, updated_at=? WHERE id=? AND deleted_at IS NULL',
        (due, utcnow(), task_id),
    )
    db.execute(
        'UPDATE workspace_modules SET due_date=? WHERE task_id=?',
        (due, task_id),
    )
    db.commit()


def send_workspace_reminders():
    """Send at most one scheduled reminder per workspace each Lagos day.

    Include only assigned, unfinished, reminder-enabled questionnaires whose
    assignment/reopening was before today. Use reminder_log(task_id, day) as an
    atomic claim so repeated timer runs cannot send two messages that day.
    """
    now = datetime.now(modular.LAGOS)
    reminder_time = setting('reminder_time', '09:00')
    if not re.fullmatch(r'(?:[01]\d|2[0-3]):[0-5]\d', reminder_time):
        raise ValueError('Set a valid Lagos reminder time (HH:MM) in Settings.')
    hour, minute = map(int, reminder_time.split(':'))
    if (now.hour, now.minute) < (hour, minute):
        return {'status': 'not_due_yet', 'sent': 0, 'failed': 0, 'skipped': 0}

    day = now.date().isoformat()
    db = get_db()
    # The legacy Technical Audit task flag is deliberately not used here:
    # Technical Audit may be submitted while CAR is still open (or vice versa).
    candidates = db.execute('''
        SELECT w.task_id, w.module, w.assigned_at, w.last_reopened_at,
               w.due_date, t.client_name, t.client_email,
               t.encrypted_token, t.due_date AS workspace_due_date
        FROM workspace_modules AS w
        JOIN tasks AS t ON t.id = w.task_id
        WHERE w.status = 'draft' AND w.reminders_enabled = 1
          AND t.deleted_at IS NULL AND t.revoked_at IS NULL
        ORDER BY w.task_id,
                 CASE w.module WHEN 'technical' THEN 0 ELSE 1 END
    ''').fetchall()

    grouped = {}
    for row in candidates:
        grouped.setdefault(row['task_id'], []).append(row)

    tally = {'status': 'complete', 'sent': 0, 'failed': 0, 'skipped': 0}
    base = (setting('public_base_url').strip().rstrip('/')
            or os.environ.get('NDPA_PUBLIC_URL', '').strip().rstrip('/'))

    for task_id, all_open_enabled in grouped.items():
        due_modules = []
        for row in all_open_enabled:
            try:
                # A newly assigned/reopened questionnaire starts reminders NEXT day.
                activity = modular._parse_time(
                    row['last_reopened_at'] or row['assigned_at']
                ).astimezone(modular.LAGOS)
            except (TypeError, ValueError, AttributeError):
                current_app.logger.warning(
                    'Invalid reminder assignment date for workspace %s, module %s',
                    task_id, row['module'],
                )
                continue
            if activity.date() < now.date():
                due_modules.append(row)

        if not due_modules or not due_modules[0]['client_email']:
            tally['skipped'] += 1
            continue

        # If the OLD module-by-module scheduler already attempted a message
        # today, don't send another while upgrading this live installation.
        old_attempt = db.execute('''
            SELECT 1 FROM module_reminder_log
            WHERE task_id = ? AND day = ? LIMIT 1
        ''', (task_id, day)).fetchone()
        if old_attempt:
            tally['skipped'] += 1
            continue

        # Unique(task_id, day) makes this claim safe across repeated timer runs
        # and concurrent scheduler processes. Commit BEFORE contacting SMTP.
        claim = db.execute('''
            INSERT OR IGNORE INTO reminder_log
                (task_id, day, status, attempted_at)
            VALUES (?, ?, 'sending', ?)
        ''', (task_id, day, utcnow()))
        db.commit()
        if claim.rowcount == 0:
            tally['skipped'] += 1
            continue

        first = due_modules[0]
        try:
            if not base.startswith(('https://', 'http://')):
                raise RuntimeError('Configure the public base URL in Settings.')
            token = decrypt(first['encrypted_token'])
            link = base + '/c/' + quote(token, safe='')
            descriptions = '\n'.join(
                '- ' + modular.MODULE_NAMES[row['module']]
                for row in due_modules
            )
            due_date = first['workspace_due_date'] or first['due_date']
            # Branding belongs to the sender, independently of the client's
            # organisation. Read it for each message, including older workspaces.
            name = company_name()
            pending = 'questionnaire' if len(due_modules) == 1 else 'questionnaires'
            message = mailer.client_message(
                first['client_email'],
                'Reminder: Your NDPA audit',
                f"Hello {first['client_name']},\n\n"
                f"{name} has requested your responses to the following "
                f"{pending}:\n{descriptions}\n\n"
                f'Expected submission date: {due_date}\n\n'
                f'Access your secure workspace: {link}\n\n'
                'You can resume your saved progress from the same link. '
                'Questionnaires already submitted do not need to be completed again.',
                company=name,
            )
            mailer.smtp_send(message)
            db.execute('''
                UPDATE reminder_log
                SET status='sent', sent_at=?, error=''
                WHERE task_id=? AND day=?
            ''', (utcnow(), task_id, day))
            tally['sent'] += 1
        except Exception as exc:
            current_app.logger.exception(
                'Workspace reminder failed for task %s', task_id
            )
            db.execute('''
                UPDATE reminder_log SET status='failed', error=?
                WHERE task_id=? AND day=?
            ''', (str(exc)[:500], task_id, day))
            tally['failed'] += 1
        db.commit()
    return tally


def register_workspace_tweaks(app):
    # The staff-permission middleware runs after this module registers.
    # These two review routes use the existing module-level permissions.
    from . import user_management
    user_management.CAR_ENDPOINTS.add('admin_car_manage')
    user_management.TECH_ENDPOINTS.add('admin_technical_review')
    # The shared reminder route checks permissions itself, for EVERY open module.
    user_management.GENERAL_ENDPOINTS.add('admin_workspace_reminders')

    original_technical_view = app.view_functions['admin_technical_task']

    @app.get('/admin/tasks/<int:task_id>/technical/review')
    @admin_required
    def admin_technical_review(task_id):
        modular._task(task_id)
        modular._row(task_id, 'technical')
        # The original technical route already supplies the saved questionnaire,
        # progress, submitted answers and evidence. Its template is read-only.
        return original_technical_view(task_id)

    @app.get('/admin/tasks/<int:task_id>/car/manage')
    @admin_required
    def admin_car_manage(task_id):
        task = modular._task(task_id)
        module = modular._row(task_id, 'car')
        submitted = module['status'] == 'submitted'
        return render_template(
            'admin_car_manage.html',
            task=task,
            module=module,
            submitted=submitted,
            progress=modular.car_progress(task_id),
            sections=modular._car_data()['sections'] if submitted else [],
            answers=modular._car_answers(task_id) if submitted else {},
            profile=modular._car_profile(task_id) if submitted else {},
        )

    @app.post('/admin/tasks/<int:task_id>/workspace-reminders')
    @admin_required
    def admin_workspace_reminders(task_id):
        """One reminder toggle for all outstanding questionnaires in a workspace."""
        csrf_check()
        modular._task(task_id)
        pending = [r for r in modular._rows(task_id) if r['status'] != 'submitted']
        if not pending:
            flash('Both questionnaires are submitted. No reminders are pending.', 'success')
            return redirect(url_for('admin_task', task_id=task_id))

        access = user_management._access(session.get('admin_id'))
        if not all(user_management._allowed(access, row['module']) for row in pending):
            abort(403)

        # If one or both are off, switch all pending modules on. If all are on,
        # turn them off. Submitted modules retain their current stored settings.
        enable = 0 if all(r['reminders_enabled'] for r in pending) else 1
        db = get_db()
        db.execute(
            "UPDATE workspace_modules SET reminders_enabled=? "
            "WHERE task_id=? AND status!='submitted'",
            (enable, task_id),
        )
        if any(r['module'] == 'technical' for r in pending):
            db.execute(
                'UPDATE tasks SET reminders_enabled=?, updated_at=? WHERE id=?',
                (enable, utcnow(), task_id),
            )
        db.commit()
        flash(
            'Automatic reminders enabled for all outstanding questionnaires.'
            if enable else 'Automatic reminders disabled for all outstanding questionnaires.',
            'success',
        )
        return redirect(url_for('admin_task', task_id=task_id))

    @app.post('/admin/tasks/<int:task_id>/shared-deadline')
    @admin_required
    def admin_workspace_shared_deadline(task_id):
        csrf_check()
        task = modular._task(task_id)
        due = (request.form.get('due_date') or '').strip()
        if not _is_valid_date(due):
            flash('Select a valid expected submission date.', 'error')
        elif due == task['due_date'] and all(
            module['due_date'] == due for module in modular._rows(task_id)
        ):
            flash('The workspace deadline has not changed.', 'success')
        else:
            _set_shared_deadline(task_id, due)
            flash('Shared deadline updated for all assigned questionnaires.', 'success')
        return redirect(url_for('admin_task', task_id=task_id))

    # Keep older legacy Technical Audit routes synchronized with the shared date.
    for endpoint in ('admin_update_due_date', 'admin_module_due'):
        original = app.view_functions.get(endpoint)
        if not original:
            continue

        @wraps(original)
        def sync_older_deadline(*args, __original=original, **kwargs):
            task_id = kwargs.get('task_id')
            module_name = kwargs.get('module')
            before_task = modular._task(task_id)['due_date'] if task_id is not None else None
            before_module = (
                modular._row(task_id, module_name)['due_date']
                if task_id is not None and module_name else None
            )
            result = __original(*args, **kwargs)
            if task_id is None:
                return result
            after_task = modular._task(task_id)['due_date']
            if module_name:
                after_module = modular._row(task_id, module_name)['due_date']
                if after_module != before_module and _is_valid_date(after_module):
                    _set_shared_deadline(task_id, after_module)
            elif after_task != before_task and _is_valid_date(after_task):
                _set_shared_deadline(task_id, after_task)
            return result

        app.view_functions[endpoint] = sync_older_deadline

    # Existing reopen endpoints retain their own archiving and notification
    # behavior. Only the deadlines are synchronized after a successful reopen.
    original_technical_reopen = app.view_functions.get('admin_reopen_task')
    if original_technical_reopen:
        @wraps(original_technical_reopen)
        def technical_reopen_shared_date(task_id):
            before = modular._task(task_id)['status']
            result = original_technical_reopen(task_id)
            task = modular._task(task_id)
            if before == 'submitted' and task['status'] == 'draft':
                _set_shared_deadline(task_id, task['due_date'])
            return result

        app.view_functions['admin_reopen_task'] = technical_reopen_shared_date

    original_car_reopen = app.view_functions.get('admin_car_reopen')
    if original_car_reopen:
        @wraps(original_car_reopen)
        def car_reopen_shared_date(task_id):
            before = modular._row(task_id, 'car')['status']
            result = original_car_reopen(task_id)
            current = modular._row(task_id, 'car')
            if before == 'submitted' and current['status'] == 'draft':
                _set_shared_deadline(task_id, current['due_date'])
            return result

        app.view_functions['admin_car_reopen'] = car_reopen_shared_date

    @app.post('/admin/questions/car/sections/new')
    @admin_required
    def admin_car_create_section():
        """Add CAR sections to the template for future assignments only."""
        csrf_check()
        title = ' '.join((request.form.get('section_name') or '').strip().split())
        catalog = ui_refinements._catalog('car')
        sections = catalog.get('sections', [])
        if not 3 <= len(title) <= 180:
            flash('Enter a section name between 3 and 180 characters.', 'error')
            return redirect(url_for('admin_car_questions') + '#create-car-section')
        if len(sections) >= 50:
            flash('The CAR questionnaire has reached the section limit.', 'error')
            return redirect(url_for('admin_car_questions') + '#create-car-section')
        if any(s['name'].casefold() == title.casefold() for s in sections):
            flash('A CAR section with that name already exists.', 'error')
            return redirect(url_for('admin_car_questions') + '#create-car-section')
        key = 'custom-' + secrets.token_hex(6)
        sections.append({'key': key, 'name': title, 'questions': []})
        ui_refinements._save_catalog('car', catalog)
        flash('New CAR section created. Add questions to it below.', 'success')
        return redirect(url_for('admin_car_questions', new_part=key) + '#create-car-question')

    # Share this sender between the scheduled worker and the management command.
    mailer.send_daily_reminders = send_workspace_reminders
    modular.send_modular_reminders = send_workspace_reminders

