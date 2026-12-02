# Project author: Oluwamayowa

"""Safe bulk deletion for the NDPA Technical Audit Portal.

This module also replaces the original single-item soft-delete and restore
handlers so that all deletion paths revoke the old client link permanently.
It relies on the existing client_security OTP check, which denies revoked links.
"""

import secrets
import shutil
from pathlib import Path

from flask import (
    abort, current_app, flash, redirect, request, session, url_for,
)

from .db import get_db, utcnow
from .security import admin_required, csrf_check

MAX_BATCH = 100


def _selected_ids():
    """Reject malformed, duplicated, empty, or unreasonably large selections."""
    values = request.form.getlist('task_ids')
    if not values or len(values) > MAX_BATCH:
        raise ValueError(f'Select between 1 and {MAX_BATCH} assignments.')

    ids = []
    for value in values:
        value = value.strip()
        if not value.isascii() or not value.isdecimal() or len(value) > 12:
            raise ValueError('An invalid assignment identifier was selected.')
        number = int(value)
        if number < 1 or number in ids:
            raise ValueError('Duplicate or invalid assignment identifiers.')
        ids.append(number)
    return ids


def _placeholders(ids):
    return ','.join('?' for _ in ids)


def _move_to_deleted(ids):
    """All-or-nothing soft delete and permanent revocation of old links."""
    db = get_db()
    marks = _placeholders(ids)
    now = utcnow()
    db.execute('BEGIN IMMEDIATE')
    try:
        rows = db.execute(
            f'SELECT id FROM tasks WHERE id IN ({marks}) AND deleted_at IS NULL',
            ids,
        ).fetchall()
        if len(rows) != len(ids):
            raise ValueError(
                'One or more assignments are unavailable or already deleted. '
                'Refresh the dashboard and select again.'
            )

        db.execute(
            f'''UPDATE tasks
                SET deleted_at=?, revoked_at=COALESCE(revoked_at, ?),
                    reminders_enabled=0, updated_at=?
                WHERE id IN ({marks}) AND deleted_at IS NULL''',
            (now, now, now, *ids),
        )
        db.execute(
            f'DELETE FROM client_otp WHERE task_id IN ({marks})', ids
        )
        db.commit()
    except Exception:
        db.rollback()
        raise


def _existing_deleted(ids):
    """Confirm the entire selection is in Deleted Items before any file move."""
    db = get_db()
    rows = db.execute(
        f'''SELECT id FROM tasks
            WHERE id IN ({_placeholders(ids)}) AND deleted_at IS NOT NULL''',
        ids,
    ).fetchall()
    if len(rows) != len(ids):
        raise ValueError(
            'One or more selected assignments are no longer in Deleted Items. '
            'Refresh the page before trying again.'
        )


def _purge_permanently(ids):
    """Delete records in one transaction; stage filesystem data for rollback.

    Files are first renamed to a private staging folder. If the database
    operation fails, they are moved back. Files are only unlinked after the
    database transaction commits. Backups are deliberately not touched.
    """
    db = get_db()
    data_root = Path(current_app.config['DATABASE']).parent
    uploads_root = Path(current_app.config['UPLOAD_DIR'])
    staging = data_root / 'purge_staging' / (
        'bulk-' + secrets.token_hex(16)
    )
    moved = []
    db.execute('BEGIN IMMEDIATE')
    try:
        _existing_deleted(ids)
        staging.mkdir(parents=True, mode=0o700, exist_ok=False)

        for task_id in ids:
            sources = (
                ('evidence', uploads_root / str(task_id)),
                ('archives', data_root / 'archives' / str(task_id)),
            )
            for label, source in sources:
                if source.is_symlink():
                    raise RuntimeError('Refusing to delete a symlinked data folder.')
                if not source.exists():
                    continue
                if not source.is_dir():
                    raise RuntimeError('An evidence or archive path is not a directory.')
                target = staging / f'{task_id}-{label}'
                source.rename(target)
                moved.append((target, source))

        db.execute(
            f'''DELETE FROM tasks WHERE id IN ({_placeholders(ids)})
                AND deleted_at IS NOT NULL''',
            ids,
        )
        db.commit()
    except Exception:
        db.rollback()
        for staged, original in reversed(moved):
            try:
                staged.rename(original)
            except OSError:
                current_app.logger.exception(
                    'CRITICAL: restore staged data manually: %s -> %s',
                    staged, original,
                )
        if staging.is_dir():
            try:
                staging.rmdir()
            except OSError:
                current_app.logger.warning(
                    'Recovery files still present at %s', staging
                )
        raise

    try:
        shutil.rmtree(staging)
    except OSError:
        current_app.logger.exception(
            'Database deletion succeeded; clean residual staged files at %s',
            staging,
        )
        return False
    return True


def register_bulk_assignment_routes(app):
    """Register new routes and fix legacy single-item delete/restore paths."""
    with app.app_context():
        db = get_db()
        columns = {c['name'] for c in db.execute('PRAGMA table_info(tasks)')}
        otp_table = db.execute("""
            SELECT name FROM sqlite_master
            WHERE type='table' AND name='client_otp'
        """).fetchone()
        if 'revoked_at' not in columns or otp_table is None:
            raise RuntimeError(
                'Install the existing client OTP/link-security update '
                'before enabling bulk deletion.'
            )
        # Previously soft-deleted records must not regain their original links
        # when an administrator restores them.
        db.execute('''
            UPDATE tasks
            SET revoked_at=COALESCE(revoked_at, deleted_at),
                reminders_enabled=0
            WHERE deleted_at IS NOT NULL
        ''')
        db.commit()

    @app.post('/admin/tasks/bulk-delete')
    @admin_required
    def admin_bulk_delete():
        csrf_check()
        try:
            ids = _selected_ids()
            _move_to_deleted(ids)
        except ValueError as exc:
            flash(str(exc), 'error')
        except Exception:
            current_app.logger.exception('Bulk soft deletion failed')
            flash('No assignments were deleted. Check the portal logs.', 'error')
        else:
            flash(
                f'{len(ids)} assignment(s) moved to Deleted Items. '
                'Their original client links have been permanently revoked.',
                'success',
            )
        return redirect(url_for('admin_dashboard'))

    @app.post('/admin/deleted/bulk-permanent-delete')
    @admin_required
    def admin_bulk_permanent_delete():
        csrf_check()
        if request.form.get('confirmation', '').strip() != 'DELETE SELECTED':
            flash('Type DELETE SELECTED exactly to confirm permanent deletion.', 'error')
            return redirect(url_for('admin_deleted'))
        try:
            ids = _selected_ids()
            cleaned = _purge_permanently(ids)
        except ValueError as exc:
            flash(str(exc), 'error')
        except Exception:
            current_app.logger.exception('Bulk permanent deletion failed')
            flash('Permanent deletion failed. Check the portal logs.', 'error')
        else:
            if cleaned:
                flash(
                    f'Permanently deleted {len(ids)} assignment(s), '
                    'their responses, evidence and revision archives.',
                    'success',
                )
            else:
                flash(
                    f'Deleted {len(ids)} assignment record(s), but some '
                    'staged files need administrator cleanup. Check logs.',
                    'error',
                )
        return redirect(url_for('admin_deleted'))

    # Preserve the existing URL and endpoint used by the View page, while
    # making single-item deletion just as secure as bulk deletion.
    @admin_required
    def secure_single_delete(task_id):
        csrf_check()
        try:
            _move_to_deleted([task_id])
        except ValueError as exc:
            flash(str(exc), 'error')
        except Exception:
            current_app.logger.exception('Single assignment deletion failed')
            flash('Could not delete this assignment.', 'error')
        else:
            flash(
                'Assignment moved to Deleted Items. Its old link is revoked.',
                'success',
            )
        return redirect(url_for('admin_dashboard'))

    @admin_required
    def secure_single_restore(task_id):
        csrf_check()
        db = get_db()
        now = utcnow()
        result = db.execute('''
            UPDATE tasks
            SET deleted_at=NULL,
                revoked_at=COALESCE(revoked_at, deleted_at),
                reminders_enabled=0, updated_at=?
            WHERE id=? AND deleted_at IS NOT NULL
        ''', (now, task_id))
        db.commit()
        if not result.rowcount:
            abort(404)
        flash(
            'Assignment restored. Its old link remains revoked. '
            'Generate a replacement link from Link Security if needed.',
            'success',
        )
        return redirect(url_for('admin_deleted'))

    if 'admin_delete_task' not in app.view_functions:
        raise RuntimeError('Missing original single-item delete endpoint.')
    if 'admin_restore_task' not in app.view_functions:
        raise RuntimeError('Missing original restore endpoint.')
    app.view_functions['admin_delete_task'] = secure_single_delete
    app.view_functions['admin_restore_task'] = secure_single_restore

    @app.before_request
    def block_invitation_to_revoked_link():
        if request.endpoint != 'admin_send_invitation' or request.method != 'POST':
            return None
        task_id = (request.view_args or {}).get('task_id')
        if task_id is None:
            return None
        row = get_db().execute(
            'SELECT revoked_at FROM tasks WHERE id=? AND deleted_at IS NULL',
            (task_id,),
        ).fetchone()
        if row and row['revoked_at'] and session.get('admin_id'):
            csrf_check()
            flash(
                'This link was revoked. Generate a replacement link '
                'before sending another invitation.', 'error'
            )
            return redirect(url_for('admin_task', task_id=task_id))
        return None
