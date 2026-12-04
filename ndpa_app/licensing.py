"""Self-hosted NDPA license integration.
Project author: Oluwamayowa.

One administrator email, one centrally issued license, one installation ID.
Trial: 7 days. Paid: 365 days. Paid verification: every 72 hours with
NO offline grace after a scheduled verification fails. Client data is never deleted.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import secrets
import sqlite3
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from urllib import request as http_request
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PrivateFormat, NoEncryption
from flask import abort, current_app, flash, g, jsonify, redirect, render_template, request, session, url_for

from .security import admin_required, csrf_check
from .db import get_db

# Shared protocol, duplicated intentionally to avoid shipping private server code.
from .license_protocol import b64, canonical, inspect, public_b64, proof, unb64

# Developer support destination used by each customer's OWN SMTP settings.
LICENSE_SUPPORT_RECIPIENT = 'oluwamayowa.eniitan@trostechnologies.com'

TRIAL_SECONDS = 7 * 86400
TRIAL_MAX_USERS = 1
TRIAL_MAX_WORKSPACES = 5
PAID_VERIFY_SECONDS = 72 * 3600
YEAR_SECONDS = 365 * 86400
LICENSE_RE = re.compile(r'^NDPA-[A-F0-9]{8}(?:-[A-F0-9]{8}){4}$')
ALLOWED_WITHOUT_ENTITLEMENT = {
    'licensing_page', 'licensing_start_trial', 'licensing_challenge',
    'licensing_activate', 'licensing_check', 'licensing_support',
    'admin_profile_email', 'admin_session_heartbeat',
    'admin_session_idle_logout',
}

# When an entitlement is missing/expired, authenticated administrators must
# still be able to sign out, maintain account security, save SMTP/branding
# settings, and manage the licence. Operational POST actions remain blocked.
ADMIN_SETUP_POST_ENDPOINTS = {
    'admin_logout', 'admin_session_heartbeat', 'admin_session_idle_logout',
    'admin_profile_email', 'licensing_start_trial', 'licensing_challenge',
    'licensing_activate', 'licensing_check', 'licensing_support',
    'admin_settings', 'admin_test_email', 'branding_settings',
    'admin_mfa_start', 'admin_mfa_resend_setup_email',
    'admin_mfa_verify_setup_email', 'admin_mfa_enable', 'admin_mfa_cancel',
    'admin_mfa_send_disable_code', 'admin_mfa_disable',
}


def _base_dir():
    database = Path(current_app.config['DATABASE']).resolve()
    # Distinct DB files in the same folder still get independent identities.
    instance_label = hashlib.sha256(str(database).encode()).hexdigest()[:20]
    root = Path(os.environ.get('NDPA_LICENSE_DATA_DIR', str(database.parent / ('licensing-' + instance_label)))).resolve()
    if not str(root).startswith(str(database.parent) + os.sep) and root != database.parent:
        raise RuntimeError('Licensing data must be beneath the persistent application data directory')
    # Installation identity lives in persistent data and travels with data backups.
    root.mkdir(mode=0o700,parents=True,exist_ok=True)
    return root


def _atomic_json(path:Path, document:dict):
    import tempfile
    raw = json.dumps(document,sort_keys=True,indent=2).encode()
    fd,temp=tempfile.mkstemp(prefix='.license-',dir=path.parent)
    try:
        with os.fdopen(fd,'wb') as f:
            os.fchmod(f.fileno(),0o600);f.write(raw);f.flush();os.fsync(f.fileno())
        os.replace(temp,path)
    finally:
        Path(temp).unlink(missing_ok=True)


def _lock():
    path=_base_dir() / 'transaction.lock'
    handle=path.open('a+b')
    os.chmod(path,0o600)
    fcntl.flock(handle,fcntl.LOCK_EX)
    return handle


def _identity():
    root=_base_dir()
    path=root/'identity.json'
    private_file=root/'installation_private.pem'
    lock=_lock()
    try:
        if path.exists() and private_file.exists():
            value=json.loads(path.read_text('utf-8'))
            from cryptography.hazmat.primitives.serialization import load_pem_private_key
            private=load_pem_private_key(private_file.read_bytes(),password=None)
        elif path.exists() != private_file.exists():
            raise RuntimeError('Installation identity is incomplete; restore matching data backup')
        else:
            private=Ed25519PrivateKey.generate()
            value={'installation_id':str(uuid.uuid4()),'public_key':public_b64(private)}
            fd=os.open(str(private_file),os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
            with os.fdopen(fd,'wb') as f:
                f.write(private.private_bytes(Encoding.PEM,PrivateFormat.PKCS8,NoEncryption()))
                f.flush();os.fsync(f.fileno())
            _atomic_json(path,value)
        if public_b64(private) != value['public_key']:
            raise RuntimeError('Installation key does not match installation identity')
        return value,private
    finally:
        fcntl.flock(lock,fcntl.LOCK_UN);lock.close()


def _read_state():
    path=_base_dir()/'state.json'
    if not path.exists():
        return {}
    value=json.loads(path.read_text('utf-8'))
    if not isinstance(value,dict):
        raise ValueError('Licensing state is not a JSON object; restore matching data backup')
    return value


def _write_state(value):
    _atomic_json(_base_dir()/'state.json',value)


DEFAULT_LICENSE_SERVER_URL = 'https://license.trostechnologies.com.ng'


def _server_url():
    """Return the central licensing API origin.

    New installations use the publisher's public HTTPS service by default.
    A loopback HTTP endpoint is permitted only for explicit same-host development.
    """
    url=(os.environ.get('NDPA_LICENSE_SERVER_URL') or DEFAULT_LICENSE_SERVER_URL).strip().rstrip('/')
    try:
        parsed=urlsplit(url)
        has_credentials=bool(parsed.username or parsed.password)
        has_extra=bool(parsed.path or parsed.query or parsed.fragment)
        local_http=(parsed.scheme == 'http' and parsed.hostname in ('localhost','127.0.0.1','::1')
                    and not has_credentials and not has_extra)
        secure_https=(parsed.scheme == 'https' and bool(parsed.hostname)
                      and not has_credentials and not has_extra)
        _ = parsed.port
    except ValueError as exc:
        raise RuntimeError('Invalid NDPA_LICENSE_SERVER_URL') from exc
    if not (secure_https or (local_http and (
            current_app.testing or os.environ.get('NDPA_LICENSE_DEV_HTTP') == '1'))):
        raise RuntimeError('Licensing requires the central HTTPS endpoint. HTTP is allowed only '
                           'for explicit same-host loopback development.')
    return url


def _validate_public_key(value):
    """Validate the public Ed25519 verification key before trusting or caching it."""
    try:
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
        raw=unb64(str(value))
        Ed25519PublicKey.from_public_bytes(raw)
        if len(raw) != 32:
            raise ValueError('Wrong Ed25519 public key length')
    except Exception as exc:
        raise RuntimeError('The licensing server returned an invalid public verification key') from exc
    return str(value)


def _public_key():
    """Use an explicitly pinned key, or fetch and persist it over trusted HTTPS.

    This permits a fresh public NDPA deployment to connect to the publisher's
    licensing service without asking the deployer to copy a key manually. Once
    fetched, the key is pinned in the installation's private persistent data.
    Existing deployments with NDPA_LICENSE_PUBLIC_KEY continue to use that pin.
    """
    value=os.environ.get('NDPA_LICENSE_PUBLIC_KEY','').strip()
    if value:
        return _validate_public_key(value)

    server_url=_server_url()
    cache_path=_base_dir()/'license_public_key.json'
    if cache_path.exists():
        try:
            cached=json.loads(cache_path.read_text('utf-8'))
            if cached.get('server_url') == server_url:
                return _validate_public_key(cached.get('public_key',''))
        except (OSError,ValueError,TypeError,AttributeError):
            current_app.logger.exception('Stored licensing public-key pin is invalid')
            raise RuntimeError('Stored licensing public-key pin is invalid; contact licensing support')

    config_url=server_url+'/api/v1/public/config'
    req=http_request.Request(config_url,headers={'Accept':'application/json'})
    try:
        with http_request.urlopen(req,timeout=8) as response:
            result=json.loads(response.read(8192))
    except (HTTPError,URLError,TimeoutError,OSError,ValueError) as exc:
        raise RuntimeError('Could not obtain the central licensing public key over HTTPS') from exc
    if not isinstance(result,dict) or not result.get('ok'):
        raise RuntimeError('Central licensing service did not provide its public configuration')
    key=_validate_public_key(result.get('license_public_key',''))
    _atomic_json(cache_path,{'server_url':server_url,'public_key':key,'fetched_at':int(time.time())})
    return key


def _api(endpoint,payload=None):
    """No credentials/client data other than admin email and license protocol metadata."""
    url=_server_url()+'/api/v1/'+endpoint
    body=json.dumps(payload or {},separators=(',',':')).encode()
    req=http_request.Request(url,method='POST',data=body,headers={'Content-Type':'application/json','Accept':'application/json'})
    try:
        with http_request.urlopen(req,timeout=8) as response:
            result=json.loads(response.read(16384))
    except HTTPError as exc:
        try: message=json.loads(exc.read(4096)).get('error','License verification rejected')
        except Exception: message='License verification rejected'
        raise ValueError(message) from exc
    except (URLError,TimeoutError,OSError) as exc:
        raise ConnectionError('Licensing server unavailable; no verification grace period applies') from exc
    if not result.get('ok'):
        raise ValueError(result.get('error','License verification rejected'))
    return result


def _signed_action(action,**extra):
    identity,private=_identity()
    envelope={'action':action,'installation_id':identity['installation_id'],
              'timestamp':int(time.time()),'nonce':secrets.token_urlsafe(24)}
    import base64
    envelope.update(extra)
    envelope['signature']=b64(private.sign(canonical(envelope)))
    return envelope


def _validate_token(value):
    identity,_=_identity()
    payload=inspect(value,_public_key())
    stamp=int(time.time())
    if payload.get('version') != 1 or payload.get('installation_id') != identity['installation_id']:
        raise ValueError('License entitlement is not for this installation')
    if payload.get('kind') not in ('trial','license') or not isinstance(payload.get('expires_at'),int):
        raise ValueError('Invalid entitlement details')
    if payload.get('kind')=='trial':
        if (payload.get('max_users') != TRIAL_MAX_USERS or
                payload.get('max_workspaces') != TRIAL_MAX_WORKSPACES):
            raise ValueError('Trial entitlement must allow exactly 1 user and 5 client workspaces')
    if payload.get('kind')=='license':
        if not payload.get('serial') or any(not isinstance(payload.get(k),int) or payload[k]<1 for k in ('max_users','max_workspaces')):
            raise ValueError('Invalid paid entitlement')
        if payload.get('next_verify_at') != payload.get('verified_at',0)+PAID_VERIFY_SECONDS:
            raise ValueError('Unexpected paid verification schedule')
    return payload


def _license_admin_email():
    # The built-in administrator's existing Users profile is the single
    # source of truth for trial registration and paid-license challenges.
    return _primary_admin_email()


def _admin_username():
    """Informational only. The admin login name is NEVER replaced with licensing email."""
    admin_id = session.get('admin_id')
    if not admin_id:
        return ''
    db = get_db()
    columns = {row['name'] for row in db.execute('PRAGMA table_info("admins")')}
    for key in ('username', 'login', 'name'):
        if key in columns and 'id' in columns:
            row = db.execute(f'SELECT "{key}" AS username FROM admins WHERE id=?', (admin_id,)).fetchone()
            if row and row['username']:
                return str(row['username'])
    return ''


def _is_supervisor():
    """Use NDPA's existing role evaluator (staff_access), not a guessed schema."""
    admin_id=session.get('admin_id')
    if not admin_id:
        return False
    try:
        from .user_management import _access, _administrator
        return bool(_administrator(_access(admin_id)))
    except (ImportError, AttributeError, KeyError, TypeError, ValueError, sqlite3.Error):
        current_app.logger.exception('Cannot resolve NDPA administrator authorization')
        return False


def _primary_admin_id():
    row = get_db().execute(
        "SELECT id FROM admins WHERE username='admin' COLLATE NOCASE LIMIT 1"
    ).fetchone()
    return int(row['id']) if row else None


def _primary_admin_email():
    """Return the built-in admin's existing Users-profile email, or empty."""
    db = get_db()
    admin_id = _primary_admin_id()
    if not admin_id:
        return ''
    for table, field in (('staff_access', 'admin_id'), ('admins', 'id')):
        columns = {col['name'] for col in db.execute(f'PRAGMA table_info("{table}")')}
        if 'email' not in columns or field not in columns:
            continue
        row = db.execute(
            f'SELECT email FROM "{table}" WHERE "{field}"=?',
            (admin_id,)
        ).fetchone()
        value = str(row['email'] or '').strip().lower() if row else ''
        if value and re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+', value) and len(value) <= 254:
            return value
    return ''


def _is_primary_admin_session():
    primary_id = _primary_admin_id()
    return bool(primary_id and session.get('admin_id') == primary_id)


def _sync_legacy_owner_email():
    """Copy a previously registered licensing email into the existing Users profile.

    Older builds stored the owner email in licensing state as well as staff_access.
    If the profile field is empty, migrate that same value into the canonical
    Users profile field. Never overwrite a non-empty profile email.
    """
    state = _read_state()
    legacy_email = str(state.get('email') or '').strip().lower()
    if not legacy_email or not re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+', legacy_email):
        return
    admin_id = _primary_admin_id()
    if not admin_id:
        return
    db = get_db()
    row = db.execute(
        'SELECT email FROM staff_access WHERE admin_id=?', (admin_id,)
    ).fetchone()
    if row and not str(row['email'] or '').strip():
        db.execute(
            'UPDATE staff_access SET email=?, updated_at=? WHERE admin_id=?',
            (legacy_email, datetime.now(timezone.utc).isoformat(timespec='seconds'), admin_id)
        )
        db.commit()


def _auto_register_trial():
    """Register a trial only after the first authenticated admin visit.

    The central seven-day clock starts only when the built-in administrator's
    existing Users-profile email is available. The operation is serialized and
    the licensing server remains responsible for idempotency and expiry.
    """
    root = _base_dir()
    with (root / 'bootstrap.lock').open('a+b') as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            state = _read_state()
            if state.get('entitlement'):
                try:
                    _validate_token(state['entitlement'])
                    return 'already_registered'
                except ValueError:
                    # Reissue the historic 2-user trial at the corrected 1/5
                    # limits without changing the central trial start date.
                    from .license_protocol import inspect as read_signature
                    old = read_signature(state['entitlement'], _public_key())
                    if old.get('kind') != 'trial' or old.get('max_users') != 2:
                        return 'invalid_local_license'
            email = _primary_admin_email()
            if not email:
                return 'awaiting_admin_email'
            if state.get('email') and state['email'] != email:
                raise ValueError(
                    'The administrator email in Users differs from the email '
                    'already registered to this installation. Contact licensing support.'
                )
            _begin_trial(email)
            return 'trial_registered'
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


from .license_quota import enforce_limits as _enforce_limits, counts as _count_rows


def _enforce_local_limits(payload):
    _enforce_limits(get_db(), payload)


def _counts():
    # Never default to zero usage on database errors: licensing must fail closed.
    return _count_rows(get_db())


def _commit_entitlement(token,email=''):
    payload=_validate_token(token)
    if email and payload.get('email')!=email:
        raise ValueError('License email does not match requested administrator account')
    state=_read_state()
    # Preserve the association established at the first successful trial registration.
    if state.get('email') and payload.get('email')!=state['email']:
        raise ValueError('License email differs from registered installation owner')
    if payload['kind']=='license':
        use=_counts()
        if use['users']>payload['max_users'] or use['workspaces']>payload['max_workspaces']:
            raise ValueError('Current usage exceeds licensed users or client workspaces. Contact Licensing Support for an adequate allocation; existing data is preserved.')
    # Always store a genuine central trial even if preexisting usage is above its cap.
    # Access is then restricted until the installation has a sufficiently sized paid license.
    _enforce_local_limits(payload)
    _write_state({'entitlement':token,'email':payload['email'],'serial':payload.get('serial'),
                  'kind':payload['kind'],'status_error':'',
                  'last_seen_at':max(int(time.time()),int(state.get('last_seen_at') or 0))})
    return payload


def _verification():
    try:
        return _verification_impl()
    except (OSError, sqlite3.Error, ValueError, RuntimeError, TypeError, KeyError) as exc:
        current_app.logger.exception('NDPA licensing verification error (operations restricted): %s',type(exc).__name__)
        return None,'licensing_unavailable'


def _verification_impl():
    state=_read_state()
    if not state.get('entitlement'):
        return None,'not_registered'
    try:payload=_validate_token(state['entitlement'])
    except (ValueError,RuntimeError) as exc:return None,'invalid_local_entitlement'
    timestamp=int(time.time())
    last_seen=state.get('last_seen_at',0)
    try:last_seen=int(last_seen)
    except (ValueError,TypeError):last_seen=0
    if timestamp + 120 < last_seen:
        return None,'clock_rollback_detected'
    # Update the monotonic wall-clock watermark under an interprocess lock.
    # This never changes the signed entitlement and prevents a stale request
    # overwriting a newly activated license from another Gunicorn worker.
    if timestamp-last_seen >= 300:
        handle=_lock()
        try:
            latest=_read_state()
            if latest.get('entitlement')==state.get('entitlement'):
                latest['last_seen_at']=max(timestamp,int(latest.get('last_seen_at') or 0))
                _write_state(latest)
        finally:
            fcntl.flock(handle,fcntl.LOCK_UN);handle.close()
    if timestamp >= payload['expires_at']:
        return None,'trial_expired' if payload['kind']=='trial' else 'license_expired'
    usage=_counts()
    if (usage['users']>payload['max_users'] or
            usage['workspaces']>payload['max_workspaces']):
        return None,'quota_exceeded'
    if payload['kind']=='trial':
        return payload,''
    if timestamp < payload['next_verify_at']:
        return payload,''
    # A due, failed verification immediately locks protected routes; no offline grace.
    try:
        response=_api('license/verify',_signed_action('license/verify',serial=payload['serial']))
        fresh=_commit_entitlement(response['entitlement'])
        if fresh['kind']!='license' or fresh['serial']!=payload['serial']:
            raise ValueError('Mismatched license revalidation')
        return fresh,''
    except (ValueError,ConnectionError,RuntimeError,KeyError) as exc:
        state['status_error']=str(exc)[:200]
        _write_state(state)
        return None,'verification_failed'


def _begin_trial(email):
    email=str(email).strip().lower()
    if not re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+',email) or len(email)>254:
        raise ValueError('Enter your administrator email address')
    # The value comes from the built-in administrator's existing Users profile.
    # The central server binds this email to the installation on trial registration.
    identity,_=_identity()
    result=_api('trial/register',_signed_action('trial/register',email=email,public_key=identity['public_key']))
    return _commit_entitlement(result['entitlement'],email=email)


def _page_data():
    try:
        state=_read_state()
    except (OSError,ValueError,RuntimeError) as exc:
        current_app.logger.exception('Unable to read licensing settings')
        state={'status_error':'Local licensing storage is unavailable. Check server logs.'}
    try:
        token=_validate_token(state['entitlement']) if state.get('entitlement') else None
    except (ValueError,RuntimeError,OSError):
        token=None
    payload,reason=_verification() if token else (None,'not_registered')
    try: identity=_identity()[0]['installation_id']
    except (OSError,RuntimeError,ValueError,KeyError): identity='Unavailable'
    try: current_counts=_counts()
    except (sqlite3.Error,ValueError,RuntimeError): current_counts={'users':'Unavailable','workspaces':'Unavailable'}
    return dict(state=state,license_entitlement=token,current=payload,reason=reason,
                counts=current_counts,account_email=_primary_admin_email(),
                primary_admin_id=_primary_admin_id(),
                login_username=_admin_username(),is_owner=_is_supervisor(),
                installation_id=identity,trial_max_users=TRIAL_MAX_USERS,
                trial_max_workspaces=TRIAL_MAX_WORKSPACES,now=int(time.time()))


def register_licensing(app):
    if getattr(app,'_ndpa_licensing_registered',False):return
    app._ndpa_licensing_registered=True

    # Register all licensing routes before the first request. The shared base
    # template uses a conditional URL and can never fail if licensing is paused.
    @app.before_request
    def license_access_guard():
        path = request.path

        # Public help remains available before login and during licence restrictions.
        if path == '/documentation' or path.startswith('/documentation/'):
            return None

        # Public landing/login and health endpoints must never reveal an
        # installation's licence status to an unauthenticated visitor.
        if (path in ('/', '/health', '/healthz', '/favicon.ico') or
                path.startswith('/static/') or path.startswith('/portal-brand/')):
            return None

        if request.endpoint in ALLOWED_WITHOUT_ENTITLEMENT:
            return None

        # Preserve the existing authentication/MFA routes. Licence status is
        # evaluated only after a staff account has successfully authenticated.
        if path in ('/admin/login', '/admin/logout', '/admin/verify',
                    '/admin/verify/send-code'):
            return None
        if path.startswith('/admin/') and any(
                part in path for part in ('reset', 'forgot', '2fa', 'otp', '/verify')):
            return None
        if path.startswith('/admin') and not session.get('admin_id'):
            return None

        # Trial registration is deferred until the first authenticated visit
        # to the dashboard. A fresh installation with no profile email simply
        # waits for the required first-login profile popup.
        if (path.startswith('/admin') and session.get('admin_id') and
                request.endpoint == 'admin_dashboard' and
                not session.get('ndpa_trial_bootstrap_attempted')):
            session['ndpa_trial_bootstrap_attempted'] = True
            if _is_primary_admin_session():
                try:
                    result = _auto_register_trial()
                    current_app.logger.info('NDPA first-login trial bootstrap: %s', result)
                except (OSError, sqlite3.Error, ValueError, RuntimeError,
                        ConnectionError, KeyError) as exc:
                    current_app.logger.exception(
                        'NDPA first-login trial registration failed: %s', exc
                    )

        entitlement, reason = _verification()
        g.ndpa_license_entitlement = entitlement
        g.ndpa_license_reason = reason

        if entitlement:
            if request.method == 'POST' and request.endpoint in (
                    'staff_user_new', 'admin_new_task'):
                current = _counts()
                limited_users = (
                    request.endpoint == 'staff_user_new' and
                    current['users'] >= entitlement['max_users']
                )
                limited_workspaces = (
                    request.endpoint == 'admin_new_task' and
                    current['workspaces'] >= entitlement['max_workspaces']
                )
                if limited_users or limited_workspaces:
                    flash(
                        'Licensed allocation reached. Contact Licensing Support '
                        'if you need more capacity.', 'error'
                    )
                    return redirect(url_for('licensing_page'))
            return None

        # Authenticated staff can still see the dashboard and existing records,
        # open Users/Settings, configure SMTP, manage 2FA and reach licensing.
        # Mutating operational actions are blocked until entitlement is restored.
        if path.startswith('/admin') and session.get('admin_id'):
            if request.method in ('GET', 'HEAD', 'OPTIONS'):
                return None
            if request.endpoint in ADMIN_SETUP_POST_ENDPOINTS:
                return None
            if path.startswith('/api/'):
                return jsonify(
                    ok=False, error='Subscription activation required',
                    reason=reason
                ), 423
            return render_template(
                'license_restricted.html', reason=reason, authenticated=True
            ), 423

        if path.startswith('/api/'):
            return jsonify(
                ok=False, error='Subscription activation required',
                reason=reason
            ), 423
        return render_template(
            'license_restricted.html', reason=reason, authenticated=False
        ), 423

    @app.context_processor
    def license_dashboard_prompt():
        """Show licence onboarding/status only after successful staff login."""
        if request.endpoint != 'admin_dashboard' or not session.get('admin_id'):
            return {'license_dashboard_prompt': None}

        try:
            profile_email = _primary_admin_email()
            primary_admin = _is_primary_admin_session()

            entitlement = getattr(g, 'ndpa_license_entitlement', None)
            reason = getattr(g, 'ndpa_license_reason', 'not_registered')
            # Reuse the guard's decision rather than verifying twice in one
            # request (important when a paid 72-hour check is due).
            # A valid existing entitlement always wins.
            if entitlement:
                return {'license_dashboard_prompt': None}

            if primary_admin and reason == 'not_registered' and not profile_email:
                return {
                    'license_dashboard_prompt': {
                        'mode': 'email',
                        'email': '',
                        'reason': 'not_registered',
                        'required': True,
                    }
                }

            if session.get('ndpa_license_notice_seen'):
                return {'license_dashboard_prompt': None}

            session['ndpa_license_notice_seen'] = True
            if reason == 'not_registered' and profile_email:
                mode = 'trial_pending'
            else:
                mode = 'restricted'
            return {
                'license_dashboard_prompt': {
                    'mode': mode,
                    'email': profile_email,
                    'reason': reason,
                    'required': False,
                }
            }
        except (OSError, sqlite3.Error, ValueError, RuntimeError, TypeError, KeyError):
            current_app.logger.exception('Unable to prepare dashboard licence notice')
            session['ndpa_license_notice_seen'] = True
            return {
                'license_dashboard_prompt': {
                    'mode': 'restricted',
                    'email': '',
                    'reason': 'licensing_unavailable',
                    'required': False,
                }
            }

    @app.get('/admin/license')
    @admin_required
    def licensing_page():
        return render_template('license_settings.html', **_page_data())

    @app.post('/admin/profile/email')
    @admin_required
    def admin_profile_email():
        """Save the built-in administrator's email in the existing Users profile.

        The profile field is the single source of truth for trial registration
        and future paid-license requests. No separate licensing-email field is
        created or maintained.
        """
        if not _is_supervisor() or not _is_primary_admin_session():
            abort(403)
        csrf_check()
        email = request.form.get('email', '').strip().lower()
        if len(email) > 254 or not re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+', email):
            flash('Enter a valid email address for the administrator profile.', 'error')
            return redirect(url_for('admin_dashboard'))

        state = _read_state()
        registered_email = str(state.get('email') or '').strip().lower()
        if registered_email and registered_email != email:
            flash(
                'This installation is already registered to a different email. '
                'Contact Licensing Support before changing the administrator email.',
                'error'
            )
            return redirect(url_for('admin_dashboard'))

        db = get_db()
        admin_id = session['admin_id']
        updated = db.execute(
            'UPDATE staff_access SET email=?, updated_at=? WHERE admin_id=?',
            (email, datetime.now(timezone.utc).isoformat(timespec='seconds'), admin_id)
        )
        if updated.rowcount != 1:
            db.rollback()
            flash(
                'The administrator Users profile could not be updated. '
                'Check User Management and try again.',
                'error'
            )
            return redirect(url_for('admin_dashboard'))
        db.commit()

        try:
            _begin_trial(email)
            session.pop('ndpa_license_notice_seen', None)
            flash(
                'Administrator email saved to the Users profile and the seven-day '
                'trial has been registered.', 'success'
            )
        except (ValueError, RuntimeError, ConnectionError) as exc:
            # Keep the profile email; the same value can be used for a safe retry.
            session.pop('ndpa_license_notice_seen', None)
            flash(
                'Administrator email saved to the Users profile. Trial registration '
                'is pending: ' + str(exc), 'error'
            )
        return redirect(url_for('admin_dashboard'))

    @app.post('/admin/license/trial')
    @admin_required
    def licensing_start_trial():
        if not _is_supervisor():abort(403)
        csrf_check()
        if _read_state().get('entitlement'):
            flash('This installation has already registered a trial or paid license.','error')
        else:
            try:
                email = _primary_admin_email()
                if not email:
                    raise ValueError('Enter the email in the built-in admin Users profile first.')
                _begin_trial(email)
                flash('Seven-day trial registered successfully.','success')
            except (ValueError,RuntimeError,ConnectionError) as exc:
                session.pop('ndpa_license_notice_seen', None)
                flash(str(exc),'error')
        return redirect(url_for('admin_dashboard'))

    @app.post('/admin/license/challenge')
    @admin_required
    def licensing_challenge():
        wants_json = (
            request.headers.get('X-Requested-With') == 'XMLHttpRequest'
            or 'application/json' in request.headers.get('Accept', '')
        )
        if not _is_supervisor():
            abort(403)
        csrf_check()
        state = _read_state()
        account_email = _primary_admin_email()
        if not account_email:
            message = 'Complete the built-in administrator email in the Users profile before requesting a license code.'
            if wants_json:
                return jsonify(ok=False, error=message), 400
            flash(message, 'error')
        elif state.get('email') and state['email'] != account_email:
            message = ('The email in the built-in administrator Users profile differs '
                       'from the email registered to this installation. Contact Licensing Support.')
            if wants_json:
                return jsonify(ok=False, error=message), 400
            flash(message, 'error')
        else:
            try:
                raw = request.form.get('license_key', '').strip().upper()
                if not LICENSE_RE.fullmatch(raw):
                    raise ValueError('Invalid license key format')
                _api(
                    'license/challenge',
                    _signed_action('license/challenge', email=account_email, license_key=raw)
                )
                # Store the key briefly in the signed Flask browser session only.
                from cryptography.fernet import Fernet
                cipher = Fernet(current_app.config['ENCRYPTION_KEY'].encode()).encrypt(raw.encode())
                session['licensing_pending_key'] = cipher.decode()
                session['licensing_pending_email'] = account_email
                session['licensing_pending_until'] = int(time.time()) + 600
                message = 'A six-digit verification code has been sent to the registered license administrator email.'
                if wants_json:
                    return jsonify(ok=True, message=message), 200
                flash(message, 'success')
            except (ValueError, RuntimeError, ConnectionError) as exc:
                if wants_json:
                    return jsonify(ok=False, error=str(exc)), 400
                flash(str(exc), 'error')
            except Exception:
                current_app.logger.exception('NDPA license challenge request failed')
                message = 'The verification code could not be requested. Please try again.'
                if wants_json:
                    return jsonify(ok=False, error=message), 502
                flash(message, 'error')
        return redirect(url_for('licensing_page'))

    @app.post('/admin/license/activate')
    @admin_required
    def licensing_activate():
        wants_json = (
            request.headers.get('X-Requested-With') == 'XMLHttpRequest'
            or 'application/json' in request.headers.get('Accept', '')
        )
        if not _is_supervisor():
            abort(403)
        csrf_check()
        pending = session.get('licensing_pending_key', '')
        if not pending or int(time.time()) >= session.get('licensing_pending_until', 0):
            session.pop('licensing_pending_key', None)
            session.pop('licensing_pending_until', None)
            message = 'License activation challenge expired. Request a new verification code.'
            if wants_json:
                return jsonify(ok=False, error=message), 400
            flash(message, 'error')
        else:
            try:
                from cryptography.fernet import Fernet
                raw = Fernet(current_app.config['ENCRYPTION_KEY'].encode()).decrypt(pending.encode(), ttl=600).decode()
                state = _read_state()
                account_email = session.get('licensing_pending_email') or _primary_admin_email()
                profile_email = _primary_admin_email()
                if not account_email or not profile_email:
                    raise ValueError('The built-in administrator email is missing from the Users profile. Request a new code after saving it.')
                if account_email != profile_email:
                    raise ValueError('The built-in administrator Users-profile email changed. Request a new verification code.')
                if state.get('email') and account_email != state['email']:
                    raise ValueError('The administrator profile email differs from the email registered to this installation. Contact Licensing Support.')
                result = _api(
                    'license/activate',
                    _signed_action('license/activate', email=account_email, license_key=raw, otp=request.form.get('otp', ''))
                )
                token = _commit_entitlement(result['entitlement'], email=account_email)
                if token.get('kind') != 'license':
                    raise ValueError('Paid license activation was not confirmed')
                session.pop('licensing_pending_key', None)
                session.pop('licensing_pending_email', None)
                session.pop('licensing_pending_until', None)
                message = 'Your licensed subscription has been activated successfully.'
                if wants_json:
                    return jsonify(ok=True, message=message), 200
                flash(message, 'success')
            except (ValueError, RuntimeError, ConnectionError, KeyError) as exc:
                if wants_json:
                    return jsonify(ok=False, error=str(exc)), 400
                flash(str(exc), 'error')
            except Exception:
                current_app.logger.exception('NDPA license activation failed')
                message = 'Could not complete activation. Check the code and try again, or request a new verification code.'
                if wants_json:
                    return jsonify(ok=False, error=message), 502
                flash(message, 'error')
        return redirect(url_for('licensing_page'))

    @app.post('/admin/license/check')
    @admin_required
    def licensing_check():
        if not _is_supervisor():abort(403)
        csrf_check()
        state=_read_state()
        try:
            payload=_validate_token(state['entitlement'])
            if payload['kind']!='license':raise ValueError('Paid license has not been activated')
            result=_api('license/verify',_signed_action('license/verify',serial=payload['serial']))
            _commit_entitlement(result['entitlement'])
            flash('License verified successfully.','success')
        except (ValueError,RuntimeError,ConnectionError,KeyError) as exc:
            state['status_error']=str(exc)[:200]
            _write_state(state)
            flash(str(exc),'error')
        return redirect(url_for('licensing_page'))

    @app.post('/admin/license/support')
    @admin_required
    def licensing_support():
        # NDPA_CUSTOMER_SMTP_SUPPORT_V1
        # Support messages go directly through THIS installation's SMTP.
        # The central licensing server is not involved in email delivery.
        if not _is_supervisor():
            abort(403)
        csrf_check()
        from email.message import EmailMessage
        from email.utils import formatdate
        from .db import setting
        from .mailer import smtp_send, MailNotConfigured
        import smtplib
        try:
            kind = str(request.form.get('kind', 'other')).strip()
            message = str(request.form.get('message', '')).strip()
            subjects = {
                'upgrade': 'Capacity increase request',
                'renewal': 'License renewal request',
                'other': 'Other licensing enquiry',
            }
            if kind not in subjects or not 12 <= len(message) <= 5000:
                raise ValueError('Enter a support message of 12 to 5000 characters')
            sender = setting('smtp_sender').strip()
            if not sender:
                raise MailNotConfigured('SMTP sender is not configured in NDPA Settings')
            # Keep the mail's From matching the customer's configured SMTP
            # identity, rather than spoofing the developer or account email.
            if any(char in sender for char in '\r\n') or '@' not in sender:
                raise ValueError('Invalid SMTP sender in NDPA Settings')
            state = _read_state()
            account_email = str(_primary_admin_email() or state.get('email') or '').strip().lower()
            installation_id = _identity()[0]['installation_id']
            email = EmailMessage()
            email['From'] = sender
            email['To'] = LICENSE_SUPPORT_RECIPIENT
            email['Subject'] = 'NDPA Licensing Support - ' + subjects[kind]
            email['Date'] = formatdate(localtime=False)
            if account_email and re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+', account_email):
                email['Reply-To'] = account_email
            email.set_content(
                'NDPA Audit Management Portal licensing enquiry\n\n'
                'Administrator email: ' + (account_email or 'Not available') + '\n'
                'Installation ID: ' + installation_id + '\n'
                'Request type: ' + subjects[kind] + '\n\n'
                'Message:\n' + message + '\n'
            )
            smtp_send(email)
            flash('Support message accepted by your configured SMTP server. Delivery depends on your mail provider.', 'success')
        except (MailNotConfigured, ValueError) as exc:
            flash(str(exc), 'error')
        except (smtplib.SMTPException, OSError, RuntimeError, KeyError) as exc:
            current_app.logger.exception('Customer SMTP support email failed: %s', type(exc).__name__)
            flash('Support email could not be sent using this installation\'s SMTP. Check Settings and send a test email.', 'error')
        return redirect(url_for('licensing_page'))

    @app.template_filter('lic_utc')
    def lic_utc(value):
        return datetime.fromtimestamp(int(value),timezone.utc).strftime('%Y-%m-%d %H:%M UTC') if value else '—'

    @app.context_processor
    def license_nav():
        # The link is optional: if licensing is later paused, no broken url_for.
        return {'license_settings_url':'/admin/license' if session.get('admin_id') else None}

    # Migrate an existing registered owner email into the canonical Users profile
    # only when that profile field is empty. Trial registration itself is deferred
    # until the built-in administrator first authenticates.
    with app.app_context():
        try:
            _sync_legacy_owner_email()
        except (OSError, sqlite3.Error, ValueError, RuntimeError, KeyError):
            app.logger.exception('Could not synchronize legacy licensing email to Users profile')

