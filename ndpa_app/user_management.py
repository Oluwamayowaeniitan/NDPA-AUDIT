# Project author: Oluwamayowa

"""Shared staff login: administrators and module-scoped staff users.

Additive to the existing admins login table. Existing accounts become administrators
only on the first installation of the staff_access table. Subsequent accounts
must have an explicit staff_access row, and every /admin route is checked here.
"""
import re
import sqlite3
from functools import wraps
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from flask import abort, current_app, flash, g, redirect, render_template, request, session, url_for
from werkzeug.security import generate_password_hash

from .db import get_db, utcnow
from .security import csrf_check, admin_required
from . import modular

SCHEMA = """
CREATE TABLE IF NOT EXISTS staff_access (
    admin_id INTEGER PRIMARY KEY REFERENCES admins(id) ON DELETE CASCADE,
    display_name TEXT NOT NULL DEFAULT '',
    email TEXT NOT NULL DEFAULT '',
    role TEXT NOT NULL CHECK(role IN ('administrator','user')),
    can_technical INTEGER NOT NULL DEFAULT 0,
    can_car INTEGER NOT NULL DEFAULT 0,
    is_active INTEGER NOT NULL DEFAULT 1,
    session_version INTEGER NOT NULL DEFAULT 1,
    created_by INTEGER REFERENCES admins(id) ON DELETE SET NULL,
    updated_at TEXT NOT NULL
);
"""

USERNAME = re.compile(r'^[A-Za-z0-9_.-]{3,64}$')
EMAIL = re.compile(r'^[^\s@]+@[^\s@]+\.[^\s@]+$')

# All users see the whole assignment register and its progress indicators.
GENERAL_ENDPOINTS = {
    'admin_dashboard', 'admin_task', 'admin_export_audits',
    'admin_logout', 'admin_session_heartbeat', 'admin_session_idle_logout',
}
TECH_ENDPOINTS = {
    'admin_technical_task', 'admin_download', 'admin_resend',
    'admin_reopen_task', 'admin_reopen_notify', 'admin_reopen_archive',
    'admin_update_due_date', 'admin_toggle_reminders',
}
CAR_ENDPOINTS = {
    'admin_car_export', 'admin_car_revision', 'admin_car_resend',
    'admin_car_reopen',
}
PREAUTH_ENDPOINTS = {
    'admin_login', 'admin_mfa_challenge', 'admin_mfa_resend_login_email'
}


def _access(admin_id):
    return get_db().execute('''
        SELECT s.*, a.username FROM staff_access s JOIN admins a ON a.id=s.admin_id
        WHERE s.admin_id=?''', (admin_id,)).fetchone()


def _administrator(row):
    return bool(row and row['role'] == 'administrator' and row['is_active'])


def _allowed(row, module):
    if _administrator(row):
        return True
    if not row or not row['is_active']:
        return False
    return ((module == 'technical' and bool(row['can_technical'])) or
            (module == 'car' and bool(row['can_car'])))


def _require_admin(view):
    @wraps(view)
    @admin_required
    def inner(*args, **kwargs):
        if not _administrator(_access(session['admin_id'])):
            abort(403)
        return view(*args, **kwargs)
    return inner


def _password_ok(password):
    return (12 <= len(password) <= 128 and
            any(c.isalpha() for c in password) and
            any(c.isdecimal() for c in password))


def _count_active_admins():
    return get_db().execute('''SELECT COUNT(*) AS n FROM staff_access
        WHERE role='administrator' AND is_active=1''').fetchone()['n']


def _credentials(form, existing=None):
    name = ' '.join((form.get('display_name') or '').split())[:120]
    email = (form.get('email') or '').strip().lower()
    role = form.get('role', '')
    technical = int(role == 'administrator' or form.get('can_technical') == 'on')
    car = int(role == 'administrator' or form.get('can_car') == 'on')
    active = int(form.get('is_active') == 'on') if existing else 1
    password = form.get('password') or ''
    if not name or not email or not EMAIL.fullmatch(email) or len(email) > 254:
        raise ValueError('Enter a valid full name and email address.')
    if role not in ('administrator', 'user'):
        raise ValueError('Select Administrator or User.')
    if role == 'user' and not (technical or car):
        raise ValueError('Give each normal user access to at least one module.')
    if (not existing or password) and not _password_ok(password):
        raise ValueError('Password must be 12–128 characters and include a letter and a number.')
    return name, email, role, technical, car, active, password


def _begin_staff_session():
    """Track account-version on top of the existing login/2FA session."""
    aid = session.get('admin_id')
    if not aid:
        return None
    row = _access(aid)
    if not row or not row['is_active']:
        session.clear()
        flash('This staff account is unavailable. Contact an administrator.', 'error')
        return redirect(url_for('admin_login'))
    session['staff_version'] = row['session_version']
    return None


def _format_lagos(value):
    if not value:
        return ''
    parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(ZoneInfo('Africa/Lagos')).strftime('%Y-%m-%d %H:%M WAT')


def register_user_management(app):
    with app.app_context():
        db = get_db()
        first_install = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='staff_access'").fetchone() is None
        db.executescript(SCHEMA)
        if first_install:
            db.execute('''INSERT INTO staff_access(admin_id,display_name,role,can_technical,
                can_car,is_active,session_version,updated_at)
                SELECT id,username,'administrator',1,1,1,1,? FROM admins''', (utcnow(),))
        db.commit()

    # Existing login, authenticator 2FA, email OTP and idle timeout stay intact.
    for name in ('admin_login', 'admin_mfa_challenge'):
        original = app.view_functions.get(name)
        if original:
            @wraps(original)
            def login_wrapper(*args, __old=original, **kwargs):
                # Sessions created before staff-version tracking must sign in again.
                if (request.method == 'GET' and session.get('admin_id') and
                        'staff_version' not in session):
                    session.clear()
                was_authenticated = bool(session.get('admin_id'))
                result = __old(*args, **kwargs)
                # Do not refresh a previously logged-in account's session version
                # without a successful new password/2FA authentication.
                if request.method == 'POST' and not was_authenticated and session.get('admin_id'):
                    invalid = _begin_staff_session()
                    if invalid is not None:
                        return invalid
                return result
            app.view_functions[name] = login_wrapper

    @app.before_request
    def check_staff_role():
        path = request.path
        if not (path == '/admin' or path.startswith('/admin/')):
            return None
        if request.endpoint in PREAUTH_ENDPOINTS:
            return None
        admin_id = session.get('admin_id')
        if not admin_id:
            return redirect(url_for('admin_login'))
        access = _access(admin_id)
        if not access or not access['is_active']:
            session.clear()
            return redirect(url_for('admin_login'))
        if 'staff_version' not in session:
            # Expire pre-upgrade sessions to avoid bypassing permission changes.
            session.clear()
            flash('Please sign in again to activate staff access controls.', 'error')
            return redirect(url_for('admin_login'))
        if session['staff_version'] != access['session_version']:
            session.clear()
            flash('Your account permissions changed. Please sign in again.', 'error')
            return redirect(url_for('admin_login'))
        g.staff_access = access
        if _administrator(access):
            return None
        endpoint = request.endpoint

        # A shared deadline affects every assigned module. Prevent indirect
        # changes through individual-module or legacy Technical Audit routes.
        if endpoint in ('admin_update_due_date', 'admin_module_due',
                        'admin_reopen_task', 'admin_car_reopen'):
            task_id = (request.view_args or {}).get('task_id')
            modules = modular._rows(task_id)
            manages_all = bool(modules and all(_allowed(access, m['module'])
                                               for m in modules))
            if endpoint in ('admin_update_due_date', 'admin_module_due') and not manages_all:
                abort(403)
            if endpoint in ('admin_reopen_task', 'admin_car_reopen') and not manages_all:
                prior = modular._task(task_id)['due_date']
                if request.form.get('due_date', '').strip() != prior:
                    abort(403)

        if endpoint in GENERAL_ENDPOINTS:
            return None
        if endpoint in TECH_ENDPOINTS and _allowed(access, 'technical'):
            return None
        if endpoint in CAR_ENDPOINTS and _allowed(access, 'car'):
            return None
        if endpoint == 'admin_new_task':
            if request.method == 'POST':
                selected = request.form.getlist('modules')
                if not selected or any(not _allowed(access, module) for module in selected):
                    abort(403)
            return None
        if endpoint == 'admin_workspace_modules':
            selected = request.form.getlist('modules')
            if not selected or any(not _allowed(access, module) for module in selected):
                abort(403)
            return None
        if endpoint in ('admin_module_due', 'admin_module_reminders'):
            if _allowed(access, (request.view_args or {}).get('module')):
                return None
            abort(403)
        if endpoint == 'admin_workspace_shared_deadline':
            task_id = (request.view_args or {}).get('task_id')
            modules = modular._rows(task_id)
            if modules and all(_allowed(access, m['module']) for m in modules):
                return None
            abort(403)

        # Deny everything else: Settings, user administration, questionnaire
        # template editing, deletion, link security and unknown future routes.
        abort(403)

    @app.context_processor
    def staff_template_context():
        access = getattr(g, 'staff_access', None)
        if not access and session.get('admin_id'):
            access = _access(session['admin_id'])
        return {
            'staff_is_admin': _administrator(access),
            'staff_role': access['role'] if access else None,
            'staff_display_name': (access['display_name'] or access['username']) if access else '',
            'staff_can_technical': _allowed(access, 'technical'),
            'staff_can_car': _allowed(access, 'car'),
        }

    @app.get('/admin/users')
    @_require_admin
    def staff_users():
        records = get_db().execute('''SELECT a.id,a.username,s.* FROM admins a
            JOIN staff_access s ON s.admin_id=a.id ORDER BY s.role,a.username''').fetchall()
        return render_template('staff_users.html', users=records)

    @app.route('/admin/users/new', methods=['GET', 'POST'])
    @_require_admin
    def staff_user_new():
        if request.method == 'GET':
            return render_template('staff_user_form.html', record=None)
        csrf_check()
        username = (request.form.get('username') or '').strip().lower()
        if not USERNAME.fullmatch(username):
            flash('Username must be 3–64 letters, numbers, periods, dashes or underscores.', 'error')
            return render_template('staff_user_form.html', record=None), 400
        try:
            name, email, role, technical, car, active, password = _credentials(request.form)
        except ValueError as exc:
            flash(str(exc), 'error')
            return render_template('staff_user_form.html', record=None), 400
        db = get_db()
        if db.execute('SELECT id FROM admins WHERE lower(username)=?', (username,)).fetchone():
            flash('Username is already taken.', 'error')
            return render_template('staff_user_form.html', record=None), 409
        try:
            db.execute('BEGIN IMMEDIATE')
            cur = db.execute('INSERT INTO admins(username,password_hash,created_at) VALUES(?,?,?)',
                             (username, generate_password_hash(password), utcnow()))
            db.execute('''INSERT INTO staff_access (admin_id,display_name,email,role,can_technical,
                        can_car,is_active,session_version,created_by,updated_at)
                        VALUES(?,?,?,?,?,?,?,?,?,?)''',
                       (cur.lastrowid, name, email, role, technical, car, active, 1,
                        session['admin_id'], utcnow()))
            db.commit()
        except sqlite3.IntegrityError:
            db.rollback()
            flash('Account could not be created. Check username uniqueness.', 'error')
            return render_template('staff_user_form.html', record=None), 409
        flash('Staff account created. Share the initial password securely.', 'success')
        return redirect(url_for('staff_users'))

    @app.route('/admin/users/<int:user_id>/edit', methods=['GET', 'POST'])
    @_require_admin
    def staff_user_edit(user_id):
        db = get_db()
        record = _access(user_id)
        if not record:
            abort(404)
        if request.method == 'GET':
            return render_template('staff_user_form.html', record=record)
        csrf_check()
        try:
            name, email, role, technical, car, active, password = _credentials(request.form, record)
        except ValueError as exc:
            flash(str(exc), 'error')
            return render_template('staff_user_form.html', record=record), 400
        if user_id == session['admin_id'] and (role != 'administrator' or not active):
            flash('You cannot demote or disable your own administrator account.', 'error')
            return redirect(url_for('staff_user_edit', user_id=user_id))

        # Take a write lock before checking the last active administrator.
        db.execute('BEGIN IMMEDIATE')
        record = _access(user_id)
        if (_administrator(record) and (role != 'administrator' or not active)
                and _count_active_admins() <= 1):
            db.rollback()
            flash('At least one active administrator account must remain.', 'error')
            return redirect(url_for('staff_user_edit', user_id=user_id))

        # Password resets and permission changes invalidate existing sessions.
        changed = (record['role'] != role or record['can_technical'] != technical or
                   record['can_car'] != car or record['is_active'] != active or bool(password))
        db.execute('''UPDATE staff_access SET display_name=?,email=?,role=?,
            can_technical=?,can_car=?,is_active=?,updated_at=?,
            session_version=session_version+? WHERE admin_id=?''',
            (name, email, role, technical, car, active, utcnow(), int(changed), user_id))
        if password:
            db.execute('UPDATE admins SET password_hash=? WHERE id=?',
                       (generate_password_hash(password), user_id))
        db.commit()
        if changed and user_id == session['admin_id']:
            session['staff_version'] = _access(user_id)['session_version']
        flash('Staff account updated.', 'success')
        return redirect(url_for('staff_users'))

    # Give normal users a Technical Audit management view without the
    # administrator-only deletion and link-management controls.
    original_technical_detail = app.view_functions.get('admin_technical_task')
    if original_technical_detail:
        @wraps(original_technical_detail)
        def staff_safe_technical_detail(task_id):
            access = _access(session.get('admin_id'))
            if _administrator(access):
                return original_technical_detail(task_id)
            if not _allowed(access, 'technical'):
                abort(403)
            task = modular._task(task_id)
            modular._row(task_id, 'technical')
            return render_template('staff_technical_task.html', task=task,
                                   progress=modular._module_progress(task_id, 'technical'))
        app.view_functions['admin_technical_task'] = staff_safe_technical_detail

    @app.get('/c/<token>/car/submitted')
    def client_car_submitted(token):
        task = modular._client(token, 'car')
        car = modular._row(task['id'], 'car')
        if car['status'] != 'submitted':
            return redirect(url_for('client_car_home', token=token))
        return render_template('client_car_submitted.html', task=task, token=token,
                               submitted_wat=_format_lagos(car['submitted_at']),
                               submitted_date=_format_lagos(car['submitted_at'])[:10])

    old_car_submit = app.view_functions.get('client_car_submit')
    if old_car_submit:
        @wraps(old_car_submit)
        def car_submit_confirmation(token):
            result = old_car_submit(token)
            task = modular._client(token, 'car')
            if modular._row(task['id'], 'car')['status'] == 'submitted':
                return redirect(url_for('client_car_submitted', token=token))
            return result
        app.view_functions['client_car_submit'] = car_submit_confirmation
