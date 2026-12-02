# Project author: Oluwamayowa

"""Optional admin 2FA: authenticator QR/TOTP or verified email codes.

Preserves optional two-factor authentication and recovery codes.
SMTP is configured under Admin > Settings. New DB columns are additive.
"""
import base64
import hashlib
import hmac
import io
import re
import secrets
import struct
import time
from email.message import EmailMessage
from email.utils import formataddr
from functools import wraps
from urllib.parse import quote, urlencode

import qrcode
from qrcode.image.svg import SvgPathImage
from flask import (
    abort, current_app, flash, jsonify, redirect, render_template,
    request, Response, session, url_for,
)
from werkzeug.security import check_password_hash

from .db import get_db, setting
from .mailer import smtp_send
from .branding import company_name
from .security import admin_required, csrf_check, decrypt, encrypt

IDLE_SECONDS = 24 * 60 * 60  # 24 hours of inactivity
ABSOLUTE_SECONDS = 0  # No absolute cutoff while the user is active
PENDING_SECONDS = 600
EMAIL_CODE_SECONDS = 600
SEND_COOLDOWN = 60
SEND_LIMIT_PER_HOUR = 6
EMAIL_PATTERN = re.compile(r'[^\s@]+@[^\s@]+\.[^\s@]+\Z')

SCHEMA = """
CREATE TABLE IF NOT EXISTS admin_mfa (
 admin_id INTEGER PRIMARY KEY REFERENCES admins(id) ON DELETE CASCADE,
 enabled INTEGER NOT NULL DEFAULT 0,
 secret_encrypted TEXT NOT NULL DEFAULT '',
 pending_encrypted TEXT NOT NULL DEFAULT '',
 last_step INTEGER NOT NULL DEFAULT -1,
 auth_epoch INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS admin_recovery_codes (
 admin_id INTEGER NOT NULL REFERENCES admins(id) ON DELETE CASCADE,
 code_hash TEXT NOT NULL,
 PRIMARY KEY (admin_id,code_hash)
);
CREATE TABLE IF NOT EXISTS admin_auth_attempts (
 key TEXT PRIMARY KEY, first_at INTEGER NOT NULL,
 failures INTEGER NOT NULL DEFAULT 0,
 blocked_until INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS admin_email_codes (
 admin_id INTEGER PRIMARY KEY REFERENCES admins(id) ON DELETE CASCADE,
 purpose TEXT NOT NULL, code_hash TEXT NOT NULL,
 expires_at INTEGER NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
 last_sent INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS admin_email_send_limits (
 admin_id INTEGER PRIMARY KEY REFERENCES admins(id) ON DELETE CASCADE,
 last_sent INTEGER NOT NULL, window_start INTEGER NOT NULL,
 sends_in_window INTEGER NOT NULL
);
"""


def _now():
    return int(time.time())


def _record(admin_id):
    return get_db().execute(
        'SELECT * FROM admin_mfa WHERE admin_id=?', (admin_id,)
    ).fetchone()


def _epoch(admin_id):
    row = _record(admin_id)
    return row['auth_epoch'] if row else 0


def _otp_at(secret, step):
    key = base64.b32decode(secret + '=' * (-len(secret) % 8), casefold=True)
    mac = hmac.new(key, struct.pack('>Q', step), hashlib.sha1).digest()
    offset = mac[-1] & 15
    return f'{(struct.unpack(">I", mac[offset:offset + 4])[0] & 0x7fffffff) % 1000000:06d}'


def _totp_step(secret, code, last_step=-1):
    if not (len(code) == 6 and code.isascii() and code.isdecimal()):
        return None
    step = _now() // 30
    for candidate in (step - 1, step, step + 1):
        if candidate > last_step and hmac.compare_digest(_otp_at(secret, candidate), code):
            return candidate
    return None


def _recovery_hash(code):
    clean = code.strip().replace('-', '').upper()
    if len(clean) != 16 or any(char not in '0123456789ABCDEF' for char in clean):
        return None
    return hmac.new(current_app.config['SECRET_KEY'].encode(),
                    ('ndpa-recovery:' + clean).encode(), hashlib.sha256).hexdigest()


def _rate_key(kind, value):
    return hashlib.sha256(('admin-auth|' + kind + '|' + value).encode()).hexdigest()


def _blocked(key):
    row = get_db().execute(
        'SELECT blocked_until FROM admin_auth_attempts WHERE key=?', (key,)
    ).fetchone()
    return bool(row and row['blocked_until'] > _now())


def _failure(key, threshold=6):
    now, db = _now(), get_db()
    row = db.execute(
        'SELECT first_at,failures FROM admin_auth_attempts WHERE key=?', (key,)
    ).fetchone()
    active = bool(row and now - row['first_at'] < 900)
    count = row['failures'] + 1 if active else 1
    start = row['first_at'] if active else now
    db.execute('''INSERT INTO admin_auth_attempts(key,first_at,failures,blocked_until)
       VALUES(?,?,?,?) ON CONFLICT(key) DO UPDATE SET
       first_at=excluded.first_at, failures=excluded.failures,
       blocked_until=excluded.blocked_until''',
       (key, start, count, start + 900 if count >= threshold else 0))
    db.commit()


def _clear_failures(key):
    db = get_db()
    db.execute('DELETE FROM admin_auth_attempts WHERE key=?', (key,))
    db.commit()


def _admin_row():
    admin_id = session.get('admin_id')
    if not admin_id:
        abort(403)
    row = get_db().execute(
        'SELECT * FROM admins WHERE id=?', (admin_id,)
    ).fetchone()
    if not row:
        _logout()
        abort(403)
    return row


def _begin_session(admin_id):
    session.clear()
    session.update(admin_id=admin_id, admin_last_activity=_now(),
                   admin_login_at=_now(), admin_auth_epoch=_epoch(admin_id),
                   csrf_token=secrets.token_urlsafe(32))
    session.permanent = True


def _logout():
    for key in ('admin_id', 'admin_last_activity', 'admin_login_at',
                'admin_auth_epoch', 'admin_pending_id', 'admin_pending_at'):
        session.pop(key, None)


def _digest(admin_id, purpose, code):
    return hmac.new(current_app.config['SECRET_KEY'].encode(),
                    f'admin-email-otp:{admin_id}:{purpose}:{code}'.encode(),
                    hashlib.sha256).hexdigest()


def _send_code(admin_id, address, purpose):
    """Issue one email OTP with per-admin cooldown + hourly limit."""
    sender = setting('smtp_sender').strip()
    if not sender:
        raise RuntimeError('Configure SMTP sender under Admin Settings first.')
    db, now = get_db(), _now()
    db.execute('BEGIN IMMEDIATE')
    try:
        previous = db.execute(
            'SELECT * FROM admin_email_send_limits WHERE admin_id=?',
            (admin_id,)
        ).fetchone()
        if previous and now - previous['last_sent'] < SEND_COOLDOWN:
            raise ValueError('Please wait 60 seconds before requesting another code.')
        active_window = previous and now - previous['window_start'] < 3600
        sent = previous['sends_in_window'] if active_window else 0
        if sent >= SEND_LIMIT_PER_HOUR:
            raise ValueError('Email code limit reached. Try again in an hour.')
        code = f'{secrets.randbelow(1000000):06d}'
        digest = _digest(admin_id, purpose, code)
        db.execute('''INSERT INTO admin_email_send_limits
          (admin_id,last_sent,window_start,sends_in_window)
          VALUES(?,?,?,?) ON CONFLICT(admin_id) DO UPDATE SET
          last_sent=excluded.last_sent, window_start=excluded.window_start,
          sends_in_window=excluded.sends_in_window''',
          (admin_id, now, previous['window_start'] if active_window else now, sent + 1))
        db.execute('''INSERT INTO admin_email_codes
          (admin_id,purpose,code_hash,expires_at,attempts,last_sent)
          VALUES(?,?,?,?,0,?) ON CONFLICT(admin_id) DO UPDATE SET
          purpose=excluded.purpose, code_hash=excluded.code_hash,
          expires_at=excluded.expires_at, attempts=0,
          last_sent=excluded.last_sent''',
          (admin_id, purpose, digest, now + EMAIL_CODE_SECONDS, now))
        db.commit()
    except Exception:
        db.rollback()
        raise

    message = EmailMessage()
    message['From'] = formataddr(('NDPA Technical Audit', sender))
    message['To'] = address
    message['Subject'] = 'NDPA administrator security verification code'
    reply_to = setting('reply_to_email').strip()
    if reply_to:
        message['Reply-To'] = reply_to
    message.set_content(
        f'Your NDPA administrator verification code is: {code}\n\n'
        'This code expires in 10 minutes. Do not share it.\n'
        'If you did not request it, contact your portal administrator.\n\n'
        f'Regards,\n{company_name()} Team\n'
    )
    try:
        smtp_send(message)
    except Exception:
        db.execute(
            'UPDATE admin_email_codes SET expires_at=0 WHERE admin_id=? AND code_hash=?',
            (admin_id, digest)
        )
        db.commit()
        raise RuntimeError(
            'Unable to send verification email. Check SMTP configuration.'
        ) from None


def _consume_email_code(admin_id, purpose, candidate):
    db = get_db()
    db.execute('BEGIN IMMEDIATE')
    try:
        row = db.execute(
            'SELECT * FROM admin_email_codes WHERE admin_id=?', (admin_id,)
        ).fetchone()
        if not row or row['purpose'] != purpose or row['expires_at'] <= _now() or row['attempts'] >= 5:
            db.rollback()
            return False
        ok = (len(candidate) == 6 and candidate.isascii() and candidate.isdecimal()
              and hmac.compare_digest(
                  row['code_hash'], _digest(admin_id, purpose, candidate)
              ))
        if ok:
            db.execute(
                'DELETE FROM admin_email_codes WHERE admin_id=?', (admin_id,)
            )
        else:
            db.execute(
                'UPDATE admin_email_codes SET attempts=attempts+1 WHERE admin_id=?',
                (admin_id,)
            )
        db.commit()
        return ok
    except Exception:
        db.rollback()
        raise


def _consume_factor(admin_id, code):
    """Accept selected 2FA factor or a single-use recovery code."""
    row = _record(admin_id)
    if not row or not row['enabled']:
        return False
    candidate = code.strip().replace(' ', '')
    if row['method'] == 'email' and _consume_email_code(
        admin_id, 'login', candidate
    ):
        return True
    if row['method'] == 'totp' and row['secret_encrypted']:
        step = _totp_step(
            decrypt(row['secret_encrypted']), candidate, row['last_step']
        )
        if step is not None:
            db = get_db()
            changed = db.execute(
                '''UPDATE admin_mfa SET last_step=?
                   WHERE admin_id=? AND last_step<?''',
                (step, admin_id, step)
            )
            db.commit()
            if changed.rowcount == 1:
                return True
    digest = _recovery_hash(candidate)
    if digest:
        db = get_db()
        used = db.execute(
            'DELETE FROM admin_recovery_codes WHERE admin_id=? AND code_hash=?',
            (admin_id, digest)
        )
        db.commit()
        if used.rowcount == 1:
            return True
    return False


def _finish_enrollment(admin_id, method, last_step=-1):
    codes = [secrets.token_hex(8).upper() for _ in range(8)]
    db = get_db()
    if method == 'totp':
        db.execute('''UPDATE admin_mfa SET enabled=1,method='totp',
          secret_encrypted=pending_encrypted,pending_encrypted='',
          email_address=pending_email,pending_email='',pending_email_verified=0,
          pending_method='',last_step=?,auth_epoch=auth_epoch+1
          WHERE admin_id=? AND enabled=0''', (last_step, admin_id))
    else:
        db.execute('''UPDATE admin_mfa SET enabled=1,method='email',
          secret_encrypted='',pending_encrypted='',
          email_address=pending_email,pending_email='',pending_email_verified=0,
          pending_method='',last_step=-1,auth_epoch=auth_epoch+1
          WHERE admin_id=? AND enabled=0''', (admin_id,))
    db.execute(
        'DELETE FROM admin_recovery_codes WHERE admin_id=?', (admin_id,)
    )
    db.executemany(
        'INSERT INTO admin_recovery_codes(admin_id,code_hash) VALUES(?,?)',
        [(admin_id, _recovery_hash(code)) for code in codes]
    )
    db.execute(
        'DELETE FROM admin_email_codes WHERE admin_id=?', (admin_id,)
    )
    db.commit()
    session['admin_auth_epoch'] = _epoch(admin_id)
    return render_template('admin_mfa_recovery.html', codes=codes)


def register_admin_security(app):
    with app.app_context():
        db = get_db()
        db.executescript(SCHEMA)
        columns = {
            r['name'] for r in db.execute('PRAGMA table_info(admin_mfa)')
        }
        for name, ddl in (
            ('method', "TEXT NOT NULL DEFAULT 'totp'"),
            ('email_address', "TEXT NOT NULL DEFAULT ''"),
            ('pending_method', "TEXT NOT NULL DEFAULT ''"),
            ('pending_email', "TEXT NOT NULL DEFAULT ''"),
            ('pending_email_verified', 'INTEGER NOT NULL DEFAULT 0'),
        ):
            if name not in columns:
                db.execute(
                    f'ALTER TABLE admin_mfa ADD COLUMN {name} {ddl}'
                )
        db.execute(
            """UPDATE admin_mfa SET pending_method='totp'
               WHERE pending_encrypted!='' AND pending_method=''"""
        )
        db.commit()

    @app.before_request
    def admin_idle_timeout():
        if not (request.path == '/admin' or request.path.startswith('/admin/')):
            return None
        if not session.get('admin_id'):
            return None
        now, last = _now(), int(session.get('admin_last_activity') or 0)
        logged = int(session.get('admin_login_at') or 0)
        if (not last or last > now + 30 or now - last >= IDLE_SECONDS or not logged
                or (ABSOLUTE_SECONDS > 0 and now - logged >= ABSOLUTE_SECONDS)
                or session.get('admin_auth_epoch') != _epoch(session['admin_id'])):
            _logout()
            flash('Your administrator session expired. Sign in again.', 'error')
            return redirect(url_for('admin_login'))
        session['admin_last_activity'] = now
        return None

    @app.context_processor
    def admin_mfa_template_data():
        values = dict(
            mfa_enabled=False,
            mfa_method='',
            mfa_email='',
            mfa_pending_method='',
            mfa_pending_email='',
            mfa_pending_verified=False,
            mfa_setup_secret='',
            mfa_recovery_count=0
        )
        if session.get('admin_id') and request.path.startswith('/admin/'):
            row = _record(session['admin_id'])
            if row:
                values.update(
                    mfa_enabled=bool(row['enabled']),
                    mfa_method=row['method'],
                    mfa_email=row['email_address'],
                    mfa_pending_method=row['pending_method'],
                    mfa_pending_email=row['pending_email'],
                    mfa_pending_verified=bool(row['pending_email_verified']),
                    mfa_setup_secret=decrypt(row['pending_encrypted'])
                    if row['pending_encrypted'] and not row['enabled'] else ''
                )
            values['mfa_recovery_count'] = get_db().execute(
                '''SELECT COUNT(*) AS total FROM admin_recovery_codes
                   WHERE admin_id=?''',
                (session['admin_id'],)
            ).fetchone()['total']
        return values

    @wraps(app.view_functions['admin_login'])
    def secure_admin_login():
        if session.get('admin_id'):
            return redirect(url_for('admin_dashboard'))
        if request.method == 'GET':
            return render_template('admin_login.html')
        csrf_check()
        username = request.form.get('username', '').strip()[:150]
        password = request.form.get('password', '')
        ip = request.remote_addr or 'unknown'
        keys = (
            _rate_key('password', ip + ':' + username.casefold()),
            _rate_key('login-ip', ip),
            _rate_key('login-user', username.casefold())
        )
        if any(_blocked(k) for k in keys):
            flash('Too many attempts. Try again later.', 'error')
            return render_template('admin_login.html'), 429
        admin = get_db().execute(
            'SELECT * FROM admins WHERE username=?', (username,)
        ).fetchone()
        if not admin or not check_password_hash(
            admin['password_hash'], password
        ):
            for key, threshold in zip(keys, (6, 30, 10)):
                _failure(key, threshold)
            flash('Incorrect username or password.', 'error')
            return render_template('admin_login.html'), 401
        for key in keys:
            _clear_failures(key)
        mfa = _record(admin['id'])
        if mfa and mfa['enabled']:
            session.clear()
            session['admin_pending_id'] = admin['id']
            session['admin_pending_at'] = _now()
            session['csrf_token'] = secrets.token_urlsafe(32)
            session.permanent = True
            if mfa['method'] == 'email':
                try:
                    _send_code(
                        admin['id'], mfa['email_address'], 'login'
                    )
                    flash(
                        'A verification code was sent to your registered email.',
                        'success'
                    )
                except (ValueError, RuntimeError) as exc:
                    flash(str(exc), 'error')
            return redirect(url_for('admin_mfa_challenge'))
        _begin_session(admin['id'])
        return redirect(url_for('admin_dashboard'))

    app.view_functions['admin_login'] = secure_admin_login

    @app.route('/admin/verify', methods=['GET', 'POST'])
    def admin_mfa_challenge():
        admin_id = session.get('admin_pending_id')
        started = int(session.get('admin_pending_at') or 0)
        if not admin_id or not started or _now() - started >= PENDING_SECONDS:
            _logout()
            flash('Verification expired. Sign in again.', 'error')
            return redirect(url_for('admin_login'))
        record = _record(admin_id)
        if not record or not record['enabled']:
            _logout()
            return redirect(url_for('admin_login'))
        if request.method == 'POST':
            csrf_check()
            key = _rate_key('mfa-login', str(admin_id))
            if _blocked(key):
                flash('Too many attempts. Try again later.', 'error')
                return render_template(
                    'admin_mfa_verify.html', method=record['method']
                ), 429
            if _consume_factor(
                admin_id, request.form.get('code', '')
            ):
                _clear_failures(key)
                _begin_session(admin_id)
                return redirect(url_for('admin_dashboard'))
            _failure(key, threshold=5)
            flash('Invalid or expired verification code.', 'error')
        return render_template(
            'admin_mfa_verify.html', method=record['method']
        )

    @app.post('/admin/verify/send-code')
    def admin_mfa_resend_login_email():
        csrf_check()
        admin_id = session.get('admin_pending_id')
        started = int(session.get('admin_pending_at') or 0)
        row = _record(admin_id) if admin_id else None
        if (not started or _now() - started >= PENDING_SECONDS
                or not row or not row['enabled']
                or row['method'] != 'email'):
            abort(403)
        try:
            _send_code(admin_id, row['email_address'], 'login')
            flash('A new verification code was sent.', 'success')
        except (ValueError, RuntimeError) as exc:
            flash(str(exc), 'error')
        return redirect(url_for('admin_mfa_challenge'))

    @app.post('/admin/security/mfa/start')
    @admin_required
    def admin_mfa_start():
        csrf_check()
        admin = _admin_row()
        key = _rate_key('mfa-start', str(admin['id']))
        if _blocked(key):
            flash('Too many attempts. Try later.', 'error')
            return redirect(
                url_for('admin_settings') + '#two-factor-auth'
            )
        if not check_password_hash(
            admin['password_hash'], request.form.get('password', '')
        ):
            _failure(key, threshold=5)
            flash('Current password is incorrect.', 'error')
            return redirect(
                url_for('admin_settings') + '#two-factor-auth'
            )
        _clear_failures(key)
        method = request.form.get('method', '')
        email = request.form.get('verification_email', '').strip().lower()
        if (method not in ('totp', 'email')
                or (email and (len(email) > 254
                               or not EMAIL_PATTERN.fullmatch(email)))
                or (method == 'email' and not email)):
            flash(
                'Choose a valid method and enter a valid email if required.',
                'error'
            )
            return redirect(
                url_for('admin_settings') + '#two-factor-auth'
            )
        row = _record(admin['id'])
        if row and row['enabled']:
            flash(
                'Disable your current 2FA method before switching.',
                'error'
            )
            return redirect(
                url_for('admin_settings') + '#two-factor-auth'
            )
        key_secret = (
            base64.b32encode(secrets.token_bytes(20)).decode().rstrip('=')
            if method == 'totp' else ''
        )
        db = get_db()
        db.execute('''INSERT INTO admin_mfa(
          admin_id,pending_method,pending_email,pending_encrypted,
          pending_email_verified)
          VALUES(?,?,?,?,?) ON CONFLICT(admin_id) DO UPDATE SET
          pending_method=excluded.pending_method,
          pending_email=excluded.pending_email,
          pending_encrypted=excluded.pending_encrypted,
          pending_email_verified=excluded.pending_email_verified''',
          (
              admin['id'], method, email,
              encrypt(key_secret) if key_secret else '',
              0 if email else 1
          ))
        db.execute(
            'DELETE FROM admin_email_codes WHERE admin_id=?',
            (admin['id'],)
        )
        db.commit()
        if email:
            try:
                _send_code(admin['id'], email, 'setup')
                flash(
                    'We emailed a code to verify your selected address.',
                    'success'
                )
            except (ValueError, RuntimeError) as exc:
                flash(str(exc), 'error')
        else:
            flash(
                'Scan the QR code, then confirm an authenticator code.',
                'success'
            )
        return redirect(
            url_for('admin_settings') + '#two-factor-auth'
        )

    @app.get('/admin/security/mfa/qr.svg')
    @admin_required
    def admin_mfa_qr():
        admin = _admin_row()
        row = _record(admin['id'])
        if (not row or row['enabled']
                or row['pending_method'] != 'totp'
                or not row['pending_encrypted']):
            abort(404)
        issuer = 'NDPA Technical Audit Portal'
        account = admin['username']
        label = quote(issuer + ':' + account, safe='')
        url = 'otpauth://totp/' + label + '?' + urlencode({
            'secret': decrypt(row['pending_encrypted']),
            'issuer': issuer,
            'algorithm': 'SHA1',
            'digits': '6',
            'period': '30'
        })
        qr = qrcode.QRCode(
            box_size=8,
            border=4,
            error_correction=qrcode.constants.ERROR_CORRECT_M
        )
        qr.add_data(url)
        qr.make(fit=True)
        buffer = io.BytesIO()
        qr.make_image(image_factory=SvgPathImage).save(buffer)
        return Response(
            buffer.getvalue(),
            content_type='image/svg+xml',
            headers={
                'Cache-Control': 'no-store, private',
                'X-Content-Type-Options': 'nosniff'
            }
        )

    @app.post('/admin/security/mfa/setup-email/resend')
    @admin_required
    def admin_mfa_resend_setup_email():
        csrf_check()
        admin = _admin_row()
        row = _record(admin['id'])
        if (not row or row['enabled']
                or not row['pending_email']
                or row['pending_email_verified']):
            abort(400)
        try:
            _send_code(
                admin['id'], row['pending_email'], 'setup'
            )
            flash('New verification code sent.', 'success')
        except (ValueError, RuntimeError) as exc:
            flash(str(exc), 'error')
        return redirect(
            url_for('admin_settings') + '#two-factor-auth'
        )

    @app.post('/admin/security/mfa/setup-email/verify')
    @admin_required
    def admin_mfa_verify_setup_email():
        csrf_check()
        admin = _admin_row()
        row = _record(admin['id'])
        if (not row or row['enabled']
                or not row['pending_email']
                or row['pending_email_verified']):
            abort(400)
        key = _rate_key('mfa-setup-email', str(admin['id']))
        if _blocked(key):
            flash('Too many attempts. Try again later.', 'error')
        elif _consume_email_code(
            admin['id'], 'setup', request.form.get('code', '').strip()
        ):
            _clear_failures(key)
            if row['pending_method'] == 'email':
                return _finish_enrollment(admin['id'], 'email')
            db = get_db()
            db.execute(
                '''UPDATE admin_mfa SET pending_email_verified=1
                   WHERE admin_id=?''',
                (admin['id'],)
            )
            db.commit()
            flash(
                'Recovery contact email verified. Confirm your '
                'authenticator code to enable 2FA.',
                'success'
            )
        else:
            _failure(key, threshold=5)
            flash('Incorrect or expired email code.', 'error')
        return redirect(
            url_for('admin_settings') + '#two-factor-auth'
        )

    @app.post('/admin/security/mfa/enable')
    @admin_required
    def admin_mfa_enable():
        csrf_check()
        admin = _admin_row()
        row = _record(admin['id'])
        if (not row or row['enabled']
                or row['pending_method'] != 'totp'
                or not row['pending_encrypted']
                or not row['pending_email_verified']):
            flash(
                'Finish authenticator and any recovery-email '
                'verification first.',
                'error'
            )
            return redirect(
                url_for('admin_settings') + '#two-factor-auth'
            )
        key = _rate_key('mfa-setup-totp', str(admin['id']))
        if _blocked(key):
            flash('Too many attempts. Try later.', 'error')
            return redirect(
                url_for('admin_settings') + '#two-factor-auth'
            )
        step = _totp_step(
            decrypt(row['pending_encrypted']),
            request.form.get('code', '').strip()
        )
        if step is None:
            _failure(key, threshold=5)
            flash(
                'Invalid authenticator code. Check the time on your phone.',
                'error'
            )
            return redirect(
                url_for('admin_settings') + '#two-factor-auth'
            )
        _clear_failures(key)
        return _finish_enrollment(admin['id'], 'totp', step)

    @app.post('/admin/security/mfa/cancel')
    @admin_required
    def admin_mfa_cancel():
        csrf_check()
        admin = _admin_row()
        db = get_db()
        db.execute('''UPDATE admin_mfa SET pending_encrypted='',
          pending_method='', pending_email='', pending_email_verified=0
          WHERE admin_id=? AND enabled=0''', (admin['id'],))
        db.execute(
            'DELETE FROM admin_email_codes WHERE admin_id=?',
            (admin['id'],)
        )
        db.commit()
        flash('Unconfirmed 2FA setup canceled.', 'success')
        return redirect(
            url_for('admin_settings') + '#two-factor-auth'
        )

    @app.post('/admin/security/mfa/disable/send-code')
    @admin_required
    def admin_mfa_send_disable_code():
        csrf_check()
        admin = _admin_row()
        row = _record(admin['id'])
        if not row or not row['enabled'] or row['method'] != 'email':
            abort(400)
        try:
            _send_code(
                admin['id'], row['email_address'], 'disable'
            )
            flash('Disable-2FA verification code sent.', 'success')
        except (ValueError, RuntimeError) as exc:
            flash(str(exc), 'error')
        return redirect(
            url_for('admin_settings') + '#two-factor-auth'
        )

    @app.post('/admin/security/mfa/disable')
    @admin_required
    def admin_mfa_disable():
        csrf_check()
        admin = _admin_row()
        key = _rate_key('mfa-disable', str(admin['id']))
        if _blocked(key):
            flash('Too many attempts. Try again later.', 'error')
            return redirect(
                url_for('admin_settings') + '#two-factor-auth'
            )
        row = _record(admin['id'])
        password_ok = check_password_hash(
            admin['password_hash'],
            request.form.get('password', '')
        )
        factor = request.form.get('code', '').strip()
        valid = False
        if password_ok and row and row['enabled']:
            if row['method'] == 'email':
                valid = _consume_email_code(
                    admin['id'], 'disable', factor
                )
                if not valid:
                    digest = _recovery_hash(factor)
                    if digest:
                        db = get_db()
                        result = db.execute(
                            '''DELETE FROM admin_recovery_codes
                               WHERE admin_id=? AND code_hash=?''',
                            (admin['id'], digest)
                        )
                        db.commit()
                        valid = result.rowcount == 1
            else:
                valid = _consume_factor(
                    admin['id'], factor
                )
        if not password_ok or not valid:
            _failure(key, threshold=5)
            flash('Password or verification code is incorrect.', 'error')
            return redirect(
                url_for('admin_settings') + '#two-factor-auth'
            )
        _clear_failures(key)
        db = get_db()
        db.execute('''UPDATE admin_mfa SET
          enabled=0,method='totp',
          secret_encrypted='',pending_encrypted='',pending_method='',
          email_address='',pending_email='',pending_email_verified=0,
          last_step=-1,auth_epoch=auth_epoch+1
          WHERE admin_id=?''', (admin['id'],))
        db.execute(
            'DELETE FROM admin_recovery_codes WHERE admin_id=?',
            (admin['id'],)
        )
        db.execute(
            'DELETE FROM admin_email_codes WHERE admin_id=?',
            (admin['id'],)
        )
        db.commit()
        session['admin_auth_epoch'] = _epoch(admin['id'])
        flash('Two-factor authentication disabled.', 'success')
        return redirect(
            url_for('admin_settings') + '#two-factor-auth'
        )

    @app.post('/admin/session/heartbeat')
    @admin_required
    def admin_session_heartbeat():
        csrf_check()
        return jsonify(ok=True)

    @app.post('/admin/session/idle-logout')
    def admin_session_idle_logout():
        csrf_check()
        _logout()
        return jsonify(ok=True)

