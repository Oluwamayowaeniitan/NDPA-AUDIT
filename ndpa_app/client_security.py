# Project author: Oluwamayowa

"""Per-assignment email OTP, link revocation, and permanent deletion.

This module uses the existing Flask session and SQLite database.
No new dependencies are required.
"""
import hashlib
import hmac
import secrets
import shutil
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from pathlib import Path

from flask import (
    abort, current_app, flash, jsonify, redirect, render_template,
    request, session, url_for,
)

from .db import get_db, setting, utcnow
from .mailer import smtp_send
from .branding import company_name
from .security import (
    admin_required, csrf_check, encrypt, new_link_token, token_hash,
)

OTP_LIFETIME = timedelta(minutes=10)
OTP_COOLDOWN = timedelta(seconds=60)
OTP_WINDOW = timedelta(hours=1)
SESSION_LIFETIME = timedelta(hours=4)
MAX_SENDS_PER_HOUR = 6
MAX_VERIFY_ATTEMPTS = 5

SCHEMA = """
CREATE TABLE IF NOT EXISTS client_otp (
    task_id INTEGER PRIMARY KEY REFERENCES tasks(id) ON DELETE CASCADE,
    code_digest TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    last_sent_at TEXT NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    window_start TEXT NOT NULL,
    sends_in_window INTEGER NOT NULL DEFAULT 0
);
"""


def now_utc():
    return datetime.now(timezone.utc)


def parse_utc(value):
    if not value:
        return None
    parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def fetch_task(token):
    if not token or len(token) > 150:
        abort(404)
    task = get_db().execute(
        'SELECT * FROM tasks WHERE token_hash=?',
        (token_hash(token),)
    ).fetchone()
    if (
        not task
        or task['deleted_at'] is not None
        or task['revoked_at'] is not None
    ):
        abort(404)
    return task


def valid_client_session(task):
    auth = session.get('ndpa_client_auth')
    if not isinstance(auth, dict):
        return False
    try:
        return (
            auth.get('task_id') == task['id']
            and hmac.compare_digest(
                str(auth.get('token_hash', '')),
                task['token_hash']
            )
            and (
                now_utc() - datetime.fromtimestamp(
                    int(auth.get('verified_at')), timezone.utc
                )
            ) < SESSION_LIFETIME
        )
    except (TypeError, ValueError, OverflowError):
        return False


def digest_for(task_id, token_digest, code):
    secret = current_app.config['SECRET_KEY'].encode('utf-8')
    payload = (
        f'ndpa-client-otp:{task_id}:{token_digest}:{code}'
    ).encode('utf-8')
    return hmac.new(
        secret, payload, hashlib.sha256
    ).hexdigest()


def due_for_revocation(task, now=None):
    now = now or now_utc()
    submitted = parse_utc(task['submitted_at'])
    return bool(
        task['status'] == 'submitted'
        and task['deleted_at'] is None
        and task['revoked_at'] is None
        and submitted is not None
        and now >= submitted + timedelta(hours=72)
    )


def revocation_pending():
    rows = get_db().execute('''
        SELECT id, organization, submitted_at, status,
               deleted_at, revoked_at
        FROM tasks
        WHERE status='submitted'
          AND deleted_at IS NULL
          AND revoked_at IS NULL
    ''').fetchall()
    return [
        row for row in rows
        if due_for_revocation(row)
    ]


def _safe_submission_dir(root, task_id):
    folder = Path(root) / str(task_id)
    if folder.is_symlink():
        raise RuntimeError(
            'Refusing to delete a symlinked evidence or archive folder.'
        )
    return folder


def register_client_security(app):
    # Additive migration: existing assignments and evidence remain intact.
    with app.app_context():
        db = get_db()
        columns = {
            row['name']
            for row in db.execute('PRAGMA table_info(tasks)')
        }
        if 'revoked_at' not in columns:
            db.execute(
                'ALTER TABLE tasks ADD COLUMN revoked_at TEXT'
            )
        db.executescript(SCHEMA)
        db.commit()

    @app.before_request
    def require_otp_for_every_client_endpoint():
        # The administrator's login never bypasses client verification.
        if not (
            request.path.startswith('/c/')
            or request.path.startswith('/api/client/')
        ):
            return None

        token = (request.view_args or {}).get('token')
        if not token:
            abort(404)

        task = fetch_task(token)
        if valid_client_session(task):
            return None

        session.pop('ndpa_client_auth', None)
        login_url = url_for(
            'client_auth_email', token=token
        )

        if request.path.startswith('/api/'):
            return jsonify(
                error='Verification required. Please log in again.',
                login_url=login_url
            ), 401

        return redirect(login_url)

    @app.before_request
    def prevent_invalid_reopening_email():
        if (
            request.endpoint != 'admin_reopen_task'
            or request.method != 'POST'
        ):
            return None

        task_id = (request.view_args or {}).get('task_id')
        row = get_db().execute(
            'SELECT revoked_at FROM tasks WHERE id=?',
            (task_id,)
        ).fetchone()

        if (
            row
            and row['revoked_at']
            and request.form.get('notify_client') == 'on'
        ):
            flash(
                'This link was revoked. Uncheck the reopening email '
                'option, reopen the assignment, then generate a '
                'replacement link under Link Security and email it '
                'to the client.',
                'error'
            )
            return redirect(
                url_for('admin_task', task_id=task_id)
            )
        return None

    @app.before_request
    def prevent_reminders_to_revoked_links():
        if (
            request.endpoint != 'admin_toggle_reminders'
            or request.method != 'POST'
        ):
            return None

        task_id = (request.view_args or {}).get('task_id')
        row = get_db().execute('''
            SELECT revoked_at, reminders_enabled
            FROM tasks WHERE id=?
        ''', (task_id,)).fetchone()

        if (
            row
            and row['revoked_at']
            and not row['reminders_enabled']
        ):
            flash(
                'Generate a replacement client link before '
                'enabling reminders.',
                'error'
            )
            return redirect(
                url_for('admin_task', task_id=task_id)
            )
        return None

    @app.context_processor
    def link_security_context():
        if (
            session.get('admin_id')
            and (
                request.path.startswith('/admin/')
                or request.path == '/admin'
            )
        ):
            task = None
            if request.endpoint == 'admin_task':
                task_id = (
                    request.view_args or {}
                ).get('task_id')
                task = get_db().execute('''
                    SELECT id, status, revoked_at
                    FROM tasks
                    WHERE id=? AND deleted_at IS NULL
                ''', (task_id,)).fetchone()

            return {
                'revocation_alerts': revocation_pending(),
                'current_link_task': task
            }

        return {
            'revocation_alerts': [],
            'current_link_task': None
        }

    @app.route(
        '/auth/client/<token>/email',
        methods=['GET', 'POST']
    )
    def client_auth_email(token):
        task = fetch_task(token)

        if valid_client_session(task):
            return redirect(
                url_for('client_home', token=token)
            )

        if request.method == 'POST':
            csrf_check()
            entered = (
                request.form.get('email', '')
                .strip()
                .casefold()
            )
            registered = (
                task['client_email']
                .strip()
                .casefold()
            )

            if (
                not entered
                or not hmac.compare_digest(
                    hashlib.sha256(
                        entered.encode()
                    ).digest(),
                    hashlib.sha256(
                        registered.encode()
                    ).digest()
                )
            ):
                flash(
                    'Unable to verify this address. Use the '
                    'email registered for this assignment.',
                    'error'
                )
                return redirect(
                    url_for('client_auth_email', token=token)
                )

            db = get_db()
            now = now_utc()
            db.execute('BEGIN IMMEDIATE')

            existing = db.execute('''
                SELECT * FROM client_otp
                WHERE task_id=?
            ''', (task['id'],)).fetchone()

            window_start = (
                parse_utc(existing['window_start'])
                if existing else None
            )

            sends = (
                existing['sends_in_window']
                if (
                    existing
                    and window_start
                    and now - window_start < OTP_WINDOW
                )
                else 0
            )

            recent = (
                parse_utc(existing['last_sent_at'])
                if existing else None
            )

            if (
                sends >= MAX_SENDS_PER_HOUR
                or (
                    recent
                    and now - recent < OTP_COOLDOWN
                )
            ):
                db.rollback()
                flash(
                    'Please wait before requesting another code. '
                    'You can request up to six codes per hour.',
                    'error'
                )
                return redirect(
                    url_for('client_auth_email', token=token)
                )

            code = f'{secrets.randbelow(1_000_000):06d}'
            digest = digest_for(
                task['id'],
                task['token_hash'],
                code
            )
            now_iso = now.isoformat(timespec='seconds')
            expires = (
                now + OTP_LIFETIME
            ).isoformat(timespec='seconds')

            db.execute('''
                INSERT INTO client_otp(
                    task_id, code_digest, expires_at,
                    last_sent_at, attempts, window_start,
                    sends_in_window
                )
                VALUES(?,?,?,?,0,?,?)
                ON CONFLICT(task_id) DO UPDATE SET
                    code_digest=excluded.code_digest,
                    expires_at=excluded.expires_at,
                    last_sent_at=excluded.last_sent_at,
                    attempts=0,
                    window_start=excluded.window_start,
                    sends_in_window=excluded.sends_in_window
            ''', (
                task['id'],
                digest,
                expires,
                now_iso,
                (
                    now_iso if sends == 0
                    else existing['window_start']
                ),
                sends + 1
            ))
            db.commit()

            sender = setting('smtp_sender').strip()
            if not sender:
                flash(
                    'Verification email is not configured. '
                    'Contact your audit administrator.',
                    'error'
                )
                return redirect(
                    url_for('client_auth_email', token=token)
                )

            msg = EmailMessage()
            msg['From'] = sender
            msg['To'] = task['client_email']
            msg['Subject'] = (
                'Your NDPA Technical Audit verification code'
            )

            reply_to = (
                setting('reply_to_email').strip()
            )
            if reply_to:
                msg['Reply-To'] = reply_to

            msg.set_content(
                f'Your NDPA Technical Audit Portal verification '
                f'code is: {code}\n\n'
                'The code expires in 10 minutes and can be '
                'used only once.\n'
                'If you did not request this code, you can '
                'ignore this email.\n\n'
                f'Regards,\n{company_name()} Team\n'
            )

            try:
                smtp_send(msg)
            except Exception:
                current_app.logger.exception(
                    'Failed to email OTP for assignment %s',
                    task['id']
                )
                db.execute('''
                    UPDATE client_otp
                    SET expires_at=?
                    WHERE task_id=?
                ''', (now_iso, task['id']))
                db.commit()

                flash(
                    'We could not send the code. Please contact '
                    'your audit administrator.',
                    'error'
                )
                return redirect(
                    url_for('client_auth_email', token=token)
                )

            session['ndpa_otp_pending'] = {
                'task_id': task['id'],
                'token_hash': task['token_hash']
            }

            return redirect(
                url_for('client_auth_code', token=token)
            )

        return render_template(
            'client_auth_email.html',
            token=token
        )

    @app.route(
        '/auth/client/<token>/code',
        methods=['GET', 'POST']
    )
    def client_auth_code(token):
        task = fetch_task(token)
        pending = session.get('ndpa_otp_pending')

        if (
            not isinstance(pending, dict)
            or pending.get('task_id') != task['id']
            or pending.get('token_hash') != task['token_hash']
        ):
            return redirect(
                url_for('client_auth_email', token=token)
            )

        if request.method == 'POST':
            csrf_check()
            code = request.form.get('code', '').strip()
            db = get_db()
            db.execute('BEGIN IMMEDIATE')

            challenge = db.execute('''
                SELECT * FROM client_otp WHERE task_id=?
            ''', (task['id'],)).fetchone()

            if (
                not challenge
                or parse_utc(
                    challenge['expires_at']
                ) <= now_utc()
                or challenge['attempts'] >= MAX_VERIFY_ATTEMPTS
            ):
                db.rollback()
                session.pop('ndpa_otp_pending', None)

                flash(
                    'The verification code has expired or been '
                    'locked. Request a new code.',
                    'error'
                )
                return redirect(
                    url_for('client_auth_email', token=token)
                )

            correct = (
                len(code) == 6
                and code.isascii()
                and code.isdigit()
                and hmac.compare_digest(
                    digest_for(
                        task['id'],
                        task['token_hash'],
                        code
                    ),
                    challenge['code_digest']
                )
            )

            if not correct:
                db.execute('''
                    UPDATE client_otp
                    SET attempts=attempts+1
                    WHERE task_id=?
                ''', (task['id'],))
                db.commit()

                flash(
                    'Incorrect code. Please check the email '
                    'or request a new code.',
                    'error'
                )
                return redirect(
                    url_for('client_auth_code', token=token)
                )

            # Keep hourly sending limits after successful login.
            db.execute('''
                UPDATE client_otp
                SET code_digest=?, expires_at=?, attempts=?
                WHERE task_id=?
            ''', (
                'used',
                now_utc().isoformat(timespec='seconds'),
                MAX_VERIFY_ATTEMPTS,
                task['id']
            ))
            db.commit()

            session.pop('ndpa_otp_pending', None)

            session['ndpa_client_auth'] = {
                'task_id': task['id'],
                'token_hash': task['token_hash'],
                'verified_at': int(
                    now_utc().timestamp()
                )
            }

            return redirect(
                url_for('client_home', token=token)
            )

        return render_template(
            'client_auth_code.html',
            token=token
        )

    @app.post('/auth/client/<token>/logout')
    def client_auth_logout(token):
        csrf_check()
        session.pop('ndpa_client_auth', None)
        session.pop('ndpa_otp_pending', None)

        return redirect(
            url_for('client_auth_email', token=token)
        )

    @app.get('/admin/link-security')
    @admin_required
    def admin_link_security():
        rows = get_db().execute('''
            SELECT
                id, organization, client_name, client_email,
                status, submitted_at, revoked_at, deleted_at
            FROM tasks
            WHERE deleted_at IS NULL
            ORDER BY id DESC
        ''').fetchall()

        return render_template(
            'admin_link_security.html',
            tasks=rows,
            due_for_revocation=due_for_revocation
        )

    @app.post(
        '/admin/tasks/<int:task_id>/revoke-link'
    )
    @admin_required
    def admin_revoke_link(task_id):
        csrf_check()
        db = get_db()

        changed = db.execute('''
            UPDATE tasks
            SET revoked_at=?
            WHERE id=?
              AND status='submitted'
              AND deleted_at IS NULL
              AND revoked_at IS NULL
        ''', (utcnow(), task_id))
        db.commit()

        if changed.rowcount:
            db.execute(
                'DELETE FROM client_otp WHERE task_id=?',
                (task_id,)
            )
            db.commit()

            flash(
                'Client link revoked. Previous client sessions '
                'cannot access this assignment.',
                'success'
            )
        else:
            flash(
                'Only submitted assignments with active links '
                'can be revoked.',
                'error'
            )

        return redirect(
            url_for('admin_link_security')
        )

    @app.post(
        '/admin/tasks/<int:task_id>/rotate-link'
    )
    @admin_required
    def admin_rotate_link(task_id):
        csrf_check()
        db = get_db()
        token = new_link_token()

        changed = db.execute('''
            UPDATE tasks
            SET
                token_hash=?,
                encrypted_token=?,
                revoked_at=NULL
            WHERE id=?
              AND status='draft'
              AND deleted_at IS NULL
              AND revoked_at IS NOT NULL
        ''', (
            token_hash(token),
            encrypt(token),
            task_id
        ))
        db.commit()

        if changed.rowcount:
            db.execute(
                'DELETE FROM client_otp WHERE task_id=?',
                (task_id,)
            )
            db.commit()

            flash(
                'A new unique link was generated. Copy it '
                'from the assignment page and share it securely.',
                'success'
            )
            return redirect(
                url_for('admin_task', task_id=task_id)
            )

        flash(
            'A replacement link can be generated only for a '
            'reopened assignment with a revoked link.',
            'error'
        )
        return redirect(
            url_for('admin_link_security')
        )

    @app.post(
        '/admin/tasks/<int:task_id>/permanent-delete'
    )
    @admin_required
    def admin_permanent_delete(task_id):
        csrf_check()

        if (
            request.form.get('confirmation', '').strip()
            != f'DELETE {task_id}'
        ):
            flash(
                f'To permanently delete assignment #{task_id}, '
                f'type DELETE {task_id} exactly.',
                'error'
            )
            return redirect(
                url_for('admin_deleted')
            )

        db = get_db()
        db.execute('BEGIN IMMEDIATE')

        row = db.execute('''
            SELECT id FROM tasks
            WHERE id=? AND deleted_at IS NOT NULL
        ''', (task_id,)).fetchone()

        if not row:
            db.rollback()
            abort(404)

        data_root = Path(
            current_app.config['DATABASE']
        ).parent

        evidence_dir = _safe_submission_dir(
            current_app.config['UPLOAD_DIR'],
            task_id
        )

        archive_dir = _safe_submission_dir(
            data_root / 'archives',
            task_id
        )

        staging = (
            data_root / 'purge_staging'
            / f'{task_id}-{secrets.token_hex(8)}'
        )

        moved = []

        try:
            staging.mkdir(
                parents=True,
                mode=0o700
            )

            for name, source in [
                ('evidence', evidence_dir),
                ('archives', archive_dir)
            ]:
                if source.exists():
                    if (
                        not source.is_dir()
                        or source.is_symlink()
                    ):
                        raise RuntimeError(
                            'Unsafe evidence/archive directory detected.'
                        )

                    target = staging / name
                    source.rename(target)
                    moved.append((target, source))

            db.execute('''
                DELETE FROM tasks
                WHERE id=? AND deleted_at IS NOT NULL
            ''', (task_id,))
            db.commit()

        except Exception:
            db.rollback()

            for source, destination in reversed(moved):
                source.rename(destination)

            if staging.exists():
                staging.rmdir()

            current_app.logger.exception(
                'Permanent deletion failed for assignment %s',
                task_id
            )

            flash(
                'Deletion could not be completed; '
                'the assignment was preserved.',
                'error'
            )

            return redirect(
                url_for('admin_deleted')
            )

        try:
            shutil.rmtree(staging)
            flash(
                f'Assignment #{task_id} and its active '
                'evidence/revision archives were permanently deleted.',
                'success'
            )
        except Exception:
            current_app.logger.exception(
                'Database deleted but staged files need cleanup: %s',
                staging
            )
            flash(
                'Assignment removed from the database. '
                'Residual files need administrator cleanup.',
                'error'
            )

        return redirect(
            url_for('admin_deleted')
        )
