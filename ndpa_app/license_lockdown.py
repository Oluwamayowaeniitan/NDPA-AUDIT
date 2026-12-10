"""Fail-closed web access when the NDPA entitlement is no longer valid.

Project author: Oluwamayowa.

This module adds a narrow, standalone post-login activation surface without
changing the existing licensing signatures, clock, key verification, database,
trial/paid expiry, credentials, or customer OTP implementation.
"""
from __future__ import annotations

import secrets
from flask import (
    current_app, jsonify, redirect, render_template, request, session, url_for,
)

# The existing sign-in/MFA endpoints must remain available so that the user
# can authenticate BEFORE seeing any subscription details.
LOGIN_ENDPOINTS = frozenset({
    'admin_login', 'admin_mfa_challenge', 'admin_mfa_resend_login_email',
})
# These are the ONLY license operations usable while an entitlement is invalid.
# Their existing handlers enforce administrator authorization and CSRF/OTP.
ACTIVATION_ENDPOINTS = frozenset({
    'licensing_challenge', 'licensing_activate',
})

# The older licensing guard already governs the first-time setup flow. Preserve
# that onboarding behavior instead of modifying first-install registration.
FIRST_INSTALL_REASON = 'not_registered'


def register_license_lockdown(app):
    """Register before the original licensing guard but after idle-session checks.

    The existing guard still protects new installations, active quotas, and
    fallback cases. This guard specifically replaces dashboard chrome with a
    standalone restricted view for expired / unusable signed entitlements.
    """
    if getattr(app, '_ndpa_expiry_lockdown_registered', False):
        return
    app._ndpa_expiry_lockdown_registered = True

    def enforce_subscription_lockdown():
        path = request.path
        endpoint = request.endpoint or ''

        # Resource delivery is not an application operation; CSS and JS are
        # necessary for the owner login / six-digit OTP dialog to work.
        if path == '/healthz' and endpoint == 'healthz':
            # Preserve a functioning liveness check even if the older
            # licensing guard predates the /healthz endpoint.
            return current_app.view_functions[endpoint]()
        if (path.startswith('/static/') or path.startswith('/portal-brand/')
                or path in ('/health', '/favicon.ico')):
            return None

        # Keep normal login, two-factor authentication and logout. The owner
        # must be able to authenticate even after a trial expires.
        if endpoint in LOGIN_ENDPOINTS or path in (
                '/admin/login', '/admin/verify', '/admin/verify/send-code',
                '/admin/logout'):
            return None

        # The actual licensing routes already check admin role, CSRF and OTP.
        # Bypassing the guard here does NOT bypass those route-level checks.
        if endpoint in ACTIVATION_ENDPOINTS and path in (
                '/admin/license/challenge', '/admin/license/activate'):
            return None

        from .licensing import _verification
        entitlement, reason = _verification()
        if entitlement is not None:
            return None  # Valid trial/paid licence: no change to current UI.

        # New installations need their original email setup and initial trial
        # flow. The existing license_access_guard remains responsible for it.
        if reason == FIRST_INSTALL_REASON:
            return None

        # Permit the original first-time admin setup if the license record is
        # genuinely absent; never allow it to reset an expired entitlement.
        if endpoint in ('licensing_set_email', 'licensing_start_trial'):
            if session.get('admin_id'):
                return redirect(url_for('licensing_page'), code=303)
            return _blocked_response(reason)

        if session.get('admin_id'):
            # On expiry, even an explicit /admin/license visit must NOT render
            # the regular base.html (with sidebar/Workspaces/navigation).
            if endpoint == 'licensing_page' and path == '/admin/license':
                from .licensing import _is_supervisor, _read_state
                try:
                    state = _read_state()
                except (OSError, RuntimeError, ValueError):
                    state = {}
                # Registered trials and paid entitlements store the owner's
                # verified email in the signed installation's local state.
                # Do not depend on private per-staff helper names, which can
                # change independently of the verification/activation API.
                account_email = str(state.get('email') or '').strip()
                session.setdefault('csrf_token', secrets.token_urlsafe(32))
                return render_template(
                    'license_lockdown.html',
                    reason=reason,
                    is_owner=_is_supervisor(),
                    account_email=account_email,
                    csrf_token=session['csrf_token'],
                    otp_pending=bool(session.get('licensing_pending_key')),
                ), 423

            if path.startswith('/api/'):
                return _blocked_response(reason)

            if path == '/' or path == '/admin' or path.startswith('/admin/'):
                # Use 303 so expired POST actions cannot be replayed at the
                # destination. Existing POST handlers never execute.
                return redirect(url_for('licensing_page'), code=303)

            # No dashboard, reports, downloads, questionnaires or client pages.
            return _blocked_response(reason)

        # Anonymous visitor: allow the normal public landing page and original
        # sign-in experience. The original licensing guard still runs below.
        # Do not reveal the owner's subscription details to anonymous clients.
        if path == '/' or path.startswith('/documentation'):
            return None
        if path.startswith('/admin'):
            return None  # Existing @admin_required / MFA handles sign-in.
        return _blocked_response(reason)

    # Staff inactivity must run first; place before all other app-level guards.
    funcs = app.before_request_funcs.setdefault(None, [])
    idle_position = 1 if funcs and funcs[0].__name__ == 'enforce_staff_session_idle' else 0
    funcs.insert(idle_position, enforce_subscription_lockdown)


def _blocked_response(reason):
    """Block all operational requests without exposing sensitive licence info."""
    if request.path.startswith('/api/') or request.is_json:
        return jsonify(ok=False, error='Application licence required'), 423
    return render_template('license_client_unavailable.html'), 423
