"""24-hour sliding administrator inactivity deadline.

Checks use the same signed session['admin_last_activity'] value maintained by
admin_security.py; there is no independent one-hour or absolute lifetime.
Client questionnaire/OTP sessions are never invalidated by an expired staff
session.  Project author: Oluwamayowa.
"""
from __future__ import annotations

import time
from flask import flash, redirect, request, session, url_for

STAFF_IDLE_SECONDS = 24 * 60 * 60


def _drop_staff_authentication() -> None:
    for key in list(session.keys()):
        if key == 'admin_id' or key.startswith(('admin_', 'staff_')):
            session.pop(key, None)
    session.modified = True


def _last_activity():
    try:
        return int(session.get('admin_last_activity') or 0)
    except (TypeError, ValueError, OverflowError):
        return 0


def register_staff_session(app):
    if getattr(app, '_ndpa_staff_session_registered', False):
        return
    app._ndpa_staff_session_registered = True

    def enforce_staff_session_idle():
        if not session.get('admin_id'):
            return None
        now = int(time.time())
        last = _last_activity()
        if not last or last > now + 30 or now - last >= STAFF_IDLE_SECONDS:
            _drop_staff_authentication()
            if request.path == '/admin' or request.path.startswith('/admin/'):
                flash('Your session expired after 24 hours of inactivity. Sign in again.', 'warning')
                return redirect(url_for('admin_login'))
        return None

    # Enforce staff authentication expiry before account/role and license checks.
    app.before_request_funcs.setdefault(None, []).insert(0, enforce_staff_session_idle)

    @app.context_processor
    def staff_session_template_vars():
        if not session.get('admin_id'):
            return {'staff_session_expires_at': 0}
        last = _last_activity()
        return {'staff_session_expires_at': last + STAFF_IDLE_SECONDS if last else 0}
