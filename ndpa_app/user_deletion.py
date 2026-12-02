"""Administrator-only deletion of NDPA staff accounts.

Project author: Oluwamayowa.

Hard deletion is deliberately conservative: reject deletions which might erase
questionnaire, task or audit records, or leave untracked user references.
"""
from __future__ import annotations

import hmac
import sqlite3

from flask import abort, flash, redirect, request, session, url_for, current_app
from werkzeug.security import check_password_hash

from .db import get_db
from .security import admin_required, csrf_check

# Authentication-only records may safely be cleared as part of deleting a login.
# User activity history and client workspaces MUST NEVER be deleted here.
AUTH_CHILD_TABLES = frozenset({
    'staff_access', 'admin_mfa', 'admin_recovery_codes',
    'admin_email_codes', 'admin_email_send_limits',
})

# If a table doesn't declare FKs, avoid silently orphaning typical author/actor
# columns. Non-authentication references block deletion; deactivate the user.
ACTOR_COLUMN_NAMES = frozenset({
    'admin_id', 'staff_user_id', 'created_by', 'updated_by',
    'assigned_to', 'assigned_user_id', 'user_id', 'deleted_by',
    'submitted_by', 'reviewed_by', 'approved_by', 'owner_id',
})


def _q(name: str) -> str:
    """Quote a database-originated SQLite identifier, never user input."""
    return '"' + str(name).replace('"', '""') + '"'


def _tables(db):
    return [r[0] for r in db.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]


def _columns(db, table):
    return {r[1] for r in db.execute(f'PRAGMA table_info({_q(table)})')}


def _admin_helpers():
    # Use the same role check as existing NDPA User Management/Appearance.
    from .user_management import _access, _administrator
    return _access, _administrator


def _administrator_only(admin_id):
    if not admin_id:
        abort(403)
    try:
        _access, _administrator = _admin_helpers()
        if not _administrator(_access(admin_id)):
            abort(403)
    except (ImportError, AttributeError) as exc:
        current_app.logger.error('Staff permission helpers unavailable: %s', exc)
        abort(403)


def _has_reference(db, table, column, user_id):
    row = db.execute(
        f'SELECT 1 FROM {_q(table)} WHERE {_q(column)}=? LIMIT 1',
        (user_id,),
    ).fetchone()
    return row is not None


def _safe_to_delete(db, user_id):
    """Return a reason to block deletion if any business/audit data references user.

    We do not cascade/delete operational data even if its FK is ON DELETE CASCADE.
    Exact inbound FK columns take precedence; typical implicit actor IDs are
    checked for older schemas without declared foreign keys.
    """
    tables = _tables(db)
    for table in tables:
        if table in AUTH_CHILD_TABLES or table == 'admins':
            continue
        columns = _columns(db, table)
        # Explicit FK references to admins or the staff profile table.
        fk_columns = set()
        for fk in db.execute(f'PRAGMA foreign_key_list({_q(table)})'):
            # SQLite FK fields: id, seq, table, from, to, on_update, on_delete, match
            if str(fk[2]).lower() in ('admins', 'staff_access'):
                fk_columns.add(str(fk[3]))
        for column in fk_columns | (columns & ACTOR_COLUMN_NAMES):
            if column not in columns:
                continue
            if _has_reference(db, table, column, user_id):
                return (f'This user is referenced by existing records in {table}. '
                        'Deactivate the account instead to preserve its history.')
    return None


def register_user_deletion(app):
    """Add the route without replacing existing User Management handlers."""
    # Some NDPA builds have endpoint allowlists; the route itself still enforces
    # administrator authorization, password re-entry and CSRF independently.
    try:
        from . import user_management
        allowed = getattr(user_management, 'GENERAL_ENDPOINTS', None)
        if hasattr(allowed, 'add'):
            allowed.add('staff_user_delete')
    except (ImportError, AttributeError):
        pass

    @app.post('/admin/users/<int:user_id>/delete')
    @admin_required
    def staff_user_delete(user_id):
        csrf_check()
        actor = session.get('admin_id')
        _administrator_only(actor)

        try:
            actor = int(actor)
            if actor == user_id:
                flash('You cannot delete your own account.', 'error')
                return redirect(url_for('staff_users'))

            db = get_db()
            row = db.execute(
                'SELECT id,username FROM admins WHERE id=?', (user_id,)
            ).fetchone()
            if row is None:
                flash('User account not found.', 'error')
                return redirect(url_for('staff_users'))
            target_username = str(row['username'])
            if target_username.strip().casefold() == 'admin':
                flash('The built-in admin account cannot be deleted.', 'error')
                return redirect(url_for('staff_users'))

            confirmation = request.form.get('confirm_username', '')
            if not hmac.compare_digest(confirmation, target_username):
                flash('Deletion cancelled: the username confirmation does not match.', 'error')
                return redirect(url_for('staff_user_edit', user_id=user_id))

            actor_row = db.execute(
                'SELECT password_hash FROM admins WHERE id=?', (actor,)
            ).fetchone()
            if not actor_row or not check_password_hash(
                actor_row['password_hash'], request.form.get('admin_password', '')
            ):
                flash('Deletion cancelled: administrator password is incorrect.', 'error')
                return redirect(url_for('staff_user_edit', user_id=user_id))

            _access, _administrator = _admin_helpers()
            target_admin = bool(_administrator(_access(user_id)))
            if target_admin:
                total_admins = sum(
                    bool(_administrator(_access(r['id'])))
                    for r in db.execute('SELECT id FROM admins').fetchall()
                )
                if total_admins <= 1:
                    flash('The last administrator cannot be deleted.', 'error')
                    return redirect(url_for('staff_users'))

            # No destructive changes to any business/audit tables.
            problem = _safe_to_delete(db, user_id)
            if problem:
                flash(problem, 'error')
                return redirect(url_for('staff_user_edit', user_id=user_id))

            # Verify FK enforcement before deleting an authentication identity.
            # Never continue if a legacy connection has it disabled.
            db.execute('PRAGMA foreign_keys=ON')
            if db.execute('PRAGMA foreign_keys').fetchone()[0] != 1:
                raise RuntimeError('Database foreign-key enforcement is unavailable')

            # The entire deletion is atomic; only authentication records are
            # removed. Other dependent records trigger rollback instead of loss.
            db.execute('SAVEPOINT ndpa_delete_user')
            try:
                tables = set(_tables(db))
                for table in AUTH_CHILD_TABLES - {'staff_access'}:
                    if table in tables and 'admin_id' in _columns(db, table):
                        db.execute(
                            f'DELETE FROM {_q(table)} WHERE admin_id=?', (user_id,)
                        )
                if 'staff_access' in tables:
                    db.execute('DELETE FROM staff_access WHERE admin_id=?', (user_id,))
                result = db.execute('DELETE FROM admins WHERE id=?', (user_id,))
                if result.rowcount != 1:
                    raise RuntimeError('Target account was changed before deletion')
                db.execute('RELEASE SAVEPOINT ndpa_delete_user')
                db.commit()
            except Exception:
                db.execute('ROLLBACK TO SAVEPOINT ndpa_delete_user')
                db.execute('RELEASE SAVEPOINT ndpa_delete_user')
                db.rollback()
                raise

            current_app.logger.warning(
                'Staff account %s deleted by administrator ID %s; '
                'client questionnaires and assessments preserved', user_id, actor
            )
            flash(f'User {target_username} permanently deleted.', 'success')
            return redirect(url_for('staff_users'))
        except (sqlite3.IntegrityError, sqlite3.OperationalError, RuntimeError) as exc:
            current_app.logger.warning('NDPA user deletion refused: %s', exc)
            flash('User could not be deleted safely. Deactivate this account '
                  'instead, or review its linked records.', 'error')
            return redirect(url_for('staff_users'))
