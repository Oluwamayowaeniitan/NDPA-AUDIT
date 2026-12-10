# Project author: Oluwamayowa

import json
import os
import secrets
import re
from pathlib import Path
from flask import Flask, flash, redirect, render_template, request, session, url_for
from werkzeug.middleware.proxy_fix import ProxyFix
from .db import close_db, init_db, setting, set_settings

BASE = Path(__file__).resolve().parent


def create_app(test_config=None):
    app = Flask(
        __name__,
        template_folder=str(BASE / 'templates'),
        static_folder=str(BASE / 'static')
    )
    # Trust exactly one reverse proxy (the local Nginx instance) only when
    # explicitly enabled. The application service must bind to loopback so
    # untrusted clients cannot inject forwarded headers directly.
    if os.environ.get('NDPA_TRUST_PROXY', '0') == '1':
        app.wsgi_app = ProxyFix(
            app.wsgi_app, x_for=1, x_proto=1, x_host=1
        )
    app.config.update(
        SECRET_KEY=os.environ.get('NDPA_SECRET_KEY', ''),
        ENCRYPTION_KEY=os.environ.get('NDPA_ENCRYPTION_KEY', ''),
        DATABASE=os.environ.get(
            'NDPA_DATABASE', '/var/lib/ndpa-audit/ndpa.sqlite3'
        ),
        UPLOAD_DIR=os.environ.get(
            'NDPA_UPLOAD_DIR', '/var/lib/ndpa-audit/uploads'
        ),
        TEMPLATE_PATH=str(BASE / 'resources' / 'template.xlsx'),
        MAX_CONTENT_LENGTH=int(os.environ.get('NDPA_UPLOAD_MB', '8'))
        * 1024 * 1024 + 128 * 1024,
        PER_FILE_LIMIT=int(os.environ.get('NDPA_UPLOAD_MB', '8'))
        * 1024 * 1024,
        TOTAL_UPLOAD_LIMIT=int(os.environ.get(
            'NDPA_TOTAL_UPLOAD_MB', '15'
        )) * 1024 * 1024,
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_NAME='ndpa_audit_session',  # distinct Flask app cookie on shared IP
        SESSION_COOKIE_SAMESITE='Lax',
        SESSION_COOKIE_SECURE=os.environ.get('NDPA_HTTPS', '0') == '1',
        PERMANENT_SESSION_LIFETIME=__import__('datetime').timedelta(
            hours=24
        ),
        SESSION_REFRESH_EACH_REQUEST=True,
    )

    if test_config:
        app.config.update(test_config)

    if not app.config['SECRET_KEY'] or not app.config['ENCRYPTION_KEY']:
        raise RuntimeError(
            'Set NDPA_SECRET_KEY and NDPA_ENCRYPTION_KEY. '
            'Run install.sh or consult README.'
        )

    (BASE / 'resources' / 'template.xlsx').stat()

    with (BASE / 'resources' / 'questionnaire.json').open(
        encoding='utf-8'
    ) as f:
        app.config['QUESTIONNAIRE'] = json.load(f)

    app.config['QUESTIONS'] = {
        q['id']: q
        for sh in app.config['QUESTIONNAIRE']['sheets']
        for grp in sh['groups']
        for q in grp['questions']
    }

    Path(app.config['UPLOAD_DIR']).mkdir(parents=True, exist_ok=True)
    Path(app.config['DATABASE']).parent.mkdir(
        parents=True, exist_ok=True
    )

    app.teardown_appcontext(close_db)

    with app.app_context():
        init_db()

    from .views import register_routes
    register_routes(app)

    from .portal_updates import register_portal_updates
    register_portal_updates(app)

    if not (BASE / 'client_security.py').is_file():
        raise RuntimeError(
            'Client OTP module is missing. Do not activate modular client access '
            'until client_security.py from the current live installation is present.'
        )

    from .client_security import register_client_security
    register_client_security(app)

    if (BASE / 'invitation_email.py').is_file():
        from .invitation_email import register_invitation_routes
        register_invitation_routes(app)

    if (BASE / 'bulk_assignments.py').is_file():
        from .bulk_assignments import register_bulk_assignment_routes
        register_bulk_assignment_routes(app)

    if (BASE / 'admin_security.py').is_file():
        from .admin_security import register_admin_security
        register_admin_security(app)

    from .modular import register_modular
    register_modular(app)

    from .ui_refinements import register_ui_refinements
    register_ui_refinements(app)

    from .workspace_tweaks import register_workspace_tweaks
    register_workspace_tweaks(app)

    # Optional administrator/user roles, authorization and CAR success page.
    # Register last so existing login, 2FA and module routes stay intact.
    from .user_management import register_user_management
    register_user_management(app)

    from .security import admin_required, csrf_check

    @app.post('/admin/settings/reminder-time')
    @admin_required
    def admin_save_reminder_time():
        csrf_check()

        selected = request.form.get('reminder_time', '').strip()

        if not re.fullmatch(
            r'(?:[01]\d|2[0-3]):[0-5]\d', selected
        ):
            flash(
                'Choose a valid reminder time in 24-hour format (HH:MM).',
                'error'
            )
        else:
            set_settings({'reminder_time': selected})
            flash(
                f'Automatic reminder time saved: {selected} '
                '(Lagos / WAT).',
                'success'
            )

        return redirect(url_for('admin_settings'))

    @app.before_request
    def initialize_csrf():
        if 'csrf_token' not in session:
            session['csrf_token'] = secrets.token_urlsafe(32)

    @app.context_processor
    def common_vars():
        return {
            'csrf_token': session.get('csrf_token', ''),
            'questionnaire': app.config['QUESTIONNAIRE'],
            'reminder_time': (
                setting('reminder_time', '09:00')
                if session.get('admin_id') else '09:00'
            )
        }

    @app.after_request
    def headers(response):
        response.headers['X-Content-Type-Options'] = 'nosniff'
        response.headers['X-Frame-Options'] = 'DENY'
        response.headers['Referrer-Policy'] = 'no-referrer'
        response.headers['Cache-Control'] = 'no-store, private'
        response.headers['Content-Security-Policy'] = (
            "default-src 'self'; img-src 'self' data:; "
            "style-src 'self'; script-src 'self'; "
            "object-src 'none'; frame-ancestors 'none'; "
            "base-uri 'self'; form-action 'self'"
        )
        return response

    @app.errorhandler(413)
    def too_large(exc):
        from flask import jsonify, request
        if request.path.startswith('/api/'):
            return jsonify(
                error='This file is too large. Review the upload limit.'
            ), 413
        return render_template(
            'error.html', code=413,
            message='Upload too large. Please choose a smaller evidence file.'
        ), 413

    @app.errorhandler(404)
    def missing(exc):
        return render_template(
            'error.html', code=404,
            message='This link is invalid or has expired.'
        ), 404

    @app.errorhandler(400)
    def bad(exc):
        from flask import request, jsonify
        if request.path.startswith('/api/'):
            return jsonify(error=str(exc.description)), 400
        return render_template(
            'error.html', code=400,
            message=str(exc.description)
        ), 400

    from .branding import register_branding
    register_branding(app)

    from .staff_session import register_staff_session
    register_staff_session(app)

    from .documentation import register_documentation
    register_documentation(app)

    from .licensing import register_licensing
    register_licensing(app)

    # Expired trials and subscriptions: activation-only screen, no dashboard.
    from .license_lockdown import register_license_lockdown
    register_license_lockdown(app)

    # Additive administrator-only user deletion; does not change existing routes.
    from .user_deletion import register_user_deletion
    register_user_deletion(app)

    return app

