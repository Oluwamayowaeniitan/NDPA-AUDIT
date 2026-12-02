"""Appearance settings for the NDPA Audit Management Portal.

Project author: Oluwamayowa.

All staff, client verification, and questionnaire pages use the same base.html
and consequently inherit this one configuration. Branding is stored alongside
the app database, never in the package's static folder.
"""
from __future__ import annotations

import colorsys
import io
import os
import re
import secrets
import unicodedata
from pathlib import Path

from flask import (abort, current_app, flash, make_response, redirect,
                   render_template, request, send_file, session, url_for)

from .db import setting, set_settings
from .security import admin_required, csrf_check

DEFAULT_PRIMARY = '#2474B8'
DEFAULT_COMPANY_NAME = 'NDPA Audit Management Portal'


def validate_company_name(raw: str) -> str:
    raw = raw or ''
    # Reject control/bidi characters BEFORE stripping so pasted newlines never
    # become email header text or invisible changes in a company identity.
    if any(unicodedata.category(char).startswith('C') for char in raw):
        raise ValueError('Company name cannot contain control characters.')
    value = unicodedata.normalize('NFC', raw).strip()
    if (not 2 <= len(value) <= 100 or any(
            unicodedata.category(char).startswith('C') for char in value)
            or any(char in '<>' for char in value)):
        raise ValueError('Enter a company name of 2–100 characters without markup or control characters.')
    return ' '.join(value.split())


def company_name() -> str:
    """Current self-hosted installation's client-facing company identity."""
    value = setting('branding_company_name', '').strip()
    if value:
        try:
            return validate_company_name(value)
        except ValueError:
            pass
    return DEFAULT_COMPANY_NAME

# Whitelisted, named, administrator-selectable themes. No arbitrary CSS input.
# Colors are dark enough to support readable button text and accents.
THEME_PRESETS = (
    ('blue', 'Classic Blue', '#2474B8'),
    ('deep-blue', 'Deep Blue', '#173A72'),
    ('navy', 'Navy', '#102A43'),
    ('green', 'Green', '#187746'),
    ('forest-green', 'Forest Green', '#245C38'),
    ('brown', 'Brown', '#79513B'),
    ('coffee', 'Coffee Brown', '#61442E'),
    ('black', 'Black', '#202124'),
    ('purple', 'Purple', '#7138A2'),
    ('plum', 'Plum', '#643F70'),
    ('teal', 'Teal', '#087D83'),
    ('red', 'Red', '#B43838'),
    ('orange', 'Burnt Orange', '#B45D22'),
    ('rose', 'Rose', '#A53D68'),
    ('slate', 'Slate Grey', '#475569'),
)
THEME_BY_KEY = {key: (name, value) for key, name, value in THEME_PRESETS}
THEME_BY_COLOUR = {value: key for key, name, value in THEME_PRESETS}
HEX = re.compile(r'#[A-Fa-f0-9]{6}\Z')
LOGO_UPLOAD_LIMIT = 3 * 1024 * 1024  # Bytes
LOGO_OUTPUT_LIMIT = 5 * 1024 * 1024
MAX_PIXELS = 12_000_000


def _brand_dir() -> Path:
    configured = current_app.config.get('NDPA_BRAND_DIR')
    if configured:
        return Path(configured).resolve()
    return Path(current_app.config['DATABASE']).resolve().parent / 'branding'


def _saved_primary() -> str:
    colour = (setting('branding_primary_colour', DEFAULT_PRIMARY)
              or DEFAULT_PRIMARY).strip()
    return colour.upper() if HEX.fullmatch(colour) else DEFAULT_PRIMARY


def _logo_active() -> bool:
    return setting('branding_logo_active', '0') == '1' and (
        _brand_dir() / 'logo.png').is_file()


def _logo_url() -> str:
    if _logo_active():
        revision = setting('branding_logo_revision', '1')
        return url_for('branding_logo') + '?v=' + revision
    return url_for('static', filename='tros-logo.png')


def _rgb(colour: str) -> tuple[int, int, int]:
    return tuple(int(colour[i:i+2], 16) for i in (1, 3, 5))


def _hex(rgb: tuple[int, int, int]) -> str:
    return '#' + ''.join(f'{min(255,max(0,round(c))):02X}' for c in rgb)


def _blend(a: str, b: str, fraction: float) -> str:
    x, y = _rgb(a), _rgb(b)
    return _hex(tuple(x[i]*(1-fraction) + y[i]*fraction for i in range(3)))


def _relative_luminance(colour: str) -> float:
    values = [v/255 for v in _rgb(colour)]
    linear = [v/12.92 if v <= 0.04045 else ((v+0.055)/1.055)**2.4
              for v in values]
    return sum(a*b for a,b in zip(linear, (0.2126,0.7152,0.0722)))


def _contrast(a: str, b: str) -> float:
    first, second = sorted((_relative_luminance(a), _relative_luminance(b)), reverse=True)
    return (first + 0.05)/(second + 0.05)


def _usable_text_color(colour: str) -> str:
    return '#102337' if _contrast(colour, '#102337') >= _contrast(colour, '#FFFFFF') else '#FFFFFF'


def _dark_text_variant(colour: str) -> str:
    """Dark accessible themed links and headings, even if primary is very pale."""
    r, g, b = (v/255 for v in _rgb(colour))
    h, l, s = colorsys.rgb_to_hls(r, g, b)
    for lightness in (min(l, .33), .29, .25, .21, .17, .12, .08):
        candidate = _hex(tuple(int(v*255) for v in colorsys.hls_to_rgb(h, lightness, s if s > .1 else 0)))
        if _contrast(candidate, '#FFFFFF') >= 5:
            return candidate
    return '#102337'


def _safe_css(primary: str) -> str:
    """Only server-validated hex numbers enter this CSS; no user-supplied CSS."""
    if not HEX.fullmatch(primary):
        primary = DEFAULT_PRIMARY
    light = _blend(primary, '#FFFFFF', .89)
    tint = _blend(primary, '#FFFFFF', .96)
    border = _blend(primary, '#FFFFFF', .70)
    deep = _dark_text_variant(primary)
    on = _usable_text_color(primary)
    border_for_button = deep if _relative_luminance(primary) > .78 else primary
    progress_fill = deep if _relative_luminance(primary) > .78 else primary
    hover = _blend(primary, '#000000', .12) if _relative_luminance(primary) < .55 else _blend(primary, '#000000', .25)
    onhover = _usable_text_color(hover)

    return f'''/* Auto-generated trusted theme stylesheet. Source: admin Appearance settings. */
:root {{
 --brand-primary:{primary}; --brand-on-primary:{on}; --brand-primary-hover:{hover};
 --brand-on-hover:{onhover}; --brand-strong:{deep}; --brand-light:{light};
 --brand-tint:{tint}; --brand-border:{border};
 --primary:{primary}; --primary-color:{primary}; --color-primary:{primary};
 --accent-color:{primary}; --blue-600:{primary}; --blue-700:{deep};
 --navy:{deep}; --blue-50:{tint}; --blue-100:{light};
}}
/* These rules load last, after app.css, blue-theme.css and modules.css. */
body {{ background:{tint}; }}
.page-heading h1, .brand strong, .panel h2, .panel h3 {{ color:{deep} !important; }}
a {{ color:{deep}; }}
.topbar, .footer {{ border-color:{border}; }}
.brand-logo {{ display:block; max-width:170px; max-height:60px; width:auto; height:auto; object-fit:contain; }}
.top-links a:hover, .backlink:hover, .table-sub a:hover {{ color:{deep} !important; }}
.eyebrow, .status-progress, .status-ongoing, .section-progress-title strong {{ color:{deep} !important; }}
.button-primary, .button.button-primary, button.button-primary, a.button-primary,
button[type="submit"].button-primary {{ background:{primary} !important; border-color:{border_for_button} !important; color:{on} !important; }}
.button-primary:hover, .button.button-primary:hover, button.button-primary:hover,
a.button-primary:hover {{ background:{hover} !important; border-color:{hover} !important; color:{onhover} !important; }}
.button-outline, .button.button-outline, .button-small.button-outline {{ border-color:{border} !important; color:{deep} !important; }}
.button-outline:hover, .button.button-outline:hover {{ background:{light} !important; }}
.button:focus-visible, button:focus-visible, input:focus-visible,
select:focus-visible, textarea:focus-visible, a:focus-visible {{ outline:3px solid {primary}; outline-offset:2px; }}
.step-icon, .question-index, .step-number, .number-badge {{ background:{light} !important; color:{deep} !important; }}
.notice-info, .alert-info {{ background:{light} !important; border-color:{border} !important; color:{deep} !important; }}
.pill-progress, .pill-info, .pill-ongoing {{ background:{light} !important; color:{deep} !important; }}
progress {{ accent-color:{primary}; }}
progress::-webkit-progress-value {{ background:{progress_fill} !important; }}
progress::-moz-progress-bar {{ background:{progress_fill} !important; }}
input[type=checkbox],input[type=radio] {{ accent-color:{primary}; }}
.tab.active, .tabs .active, .active-tab, .nav-active {{ border-color:{primary} !important; }}
.copy-field button, .back-to-top {{ background:{primary} !important; color:{on} !important; border-color:{primary} !important; }}
.account-menu summary {{ background:{light} !important; border-color:{border} !important; color:{deep} !important; }}
.account-menu-panel .account-menu-link:hover, .account-logout:hover {{ background:{light} !important; color:{deep} !important; }}
.workspace-status-pill--ongoing {{ background:{light} !important; color:{deep} !important; border-color:{border} !important; }}
.workspace-module-label--ongoing {{ color:{deep} !important; }}
/* Global header navigation and avatar inherit the Appearance preset. */
.top-links > a {{ color:{deep} !important; border-color:{border} !important; }}
.top-links > a:hover, .top-links > a:focus-visible {{ color:{primary} !important; background:{tint} !important; }}
.account-menu summary {{ background:{primary} !important; color:{on} !important; border-color:{border_for_button} !important; }}
.account-menu summary:hover, .account-menu[open] summary {{ background:{hover} !important; color:{onhover} !important; border-color:{hover} !important; }}
.account-menu summary .account-avatar-icon {{ display:block; width:19px; height:19px; stroke:currentColor !important; fill:none !important; }}
.account-menu-panel {{ background:#FFFFFF !important; border-color:{border} !important; }}
.account-menu-panel .account-menu-heading {{ color:{deep} !important; }}
.account-menu-panel .account-menu-link, .account-menu-panel .account-logout {{ color:{deep} !important; background:{tint} !important; }}
.account-menu-panel .account-menu-link:hover, .account-menu-panel .account-logout:hover {{ color:{deep} !important; background:{light} !important; }}
.account-menu-panel .account-menu-link:focus-visible, .account-menu-panel .account-logout:focus-visible {{ outline-color:{primary} !important; }}
.account-menu-divider {{ background:{border} !important; }}
.topbar {{ background:#FFFFFF !important; }}
/* Red overdue and green submitted remain semantic status colours. */
.branding-preview {{ display:flex; align-items:center; gap:18px; flex-wrap:wrap; }}
.branding-preview-img {{ display:block; max-width:220px; max-height:100px; width:auto; height:auto; object-fit:contain; }}
'''


def _admin_only() -> None:
    """Fail closed when staff-role authorization is unavailable."""
    try:
        from .user_management import _access, _administrator
        access = _access(session.get('admin_id'))
        if not _administrator(access):
            abort(403)
    except ImportError:
        current_app.logger.error('User-management permission helper is unavailable')
        abort(403)


def _validated_logo(upload) -> bytes:
    if not upload or not upload.filename:
        raise ValueError('Select a logo image first.')
    from PIL import Image, ImageOps, UnidentifiedImageError

    raw = upload.stream.read(LOGO_UPLOAD_LIMIT + 1)
    if not raw:
        raise ValueError('The selected image is empty.')
    if len(raw) > LOGO_UPLOAD_LIMIT:
        raise ValueError('Maximum logo upload size is 3 MB.')

    # Check decoded pixels, not just filename or the MIME type declared by client.
    try:
        Image.MAX_IMAGE_PIXELS = MAX_PIXELS
        with Image.open(io.BytesIO(raw)) as im:
            if im.format not in ('PNG', 'JPEG', 'WEBP'):
                raise ValueError('Use PNG, JPG or WebP. SVG and animated images are not accepted.')
            if getattr(im, 'n_frames', 1) > 1 or im.width * im.height > MAX_PIXELS:
                raise ValueError('Animated or excessively large images are not accepted.')
            im.load()
            picture = ImageOps.exif_transpose(im)
            picture = picture.convert('RGBA')
            picture.thumbnail((1600, 600), Image.Resampling.LANCZOS)
            buffer = io.BytesIO()
            picture.save(buffer, format='PNG', optimize=True)
            output = buffer.getvalue()
            if len(output) > LOGO_OUTPUT_LIMIT:
                raise ValueError('Logo is too complex or large after processing.')
            return output
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError) as exc:
        if isinstance(exc, ValueError):
            raise
        raise ValueError('This file is not a supported, valid logo image.') from exc


def _save_logo(data: bytes) -> None:
    directory = _brand_dir()
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    destination = directory / 'logo.png'
    pending = directory / ('.pending-' + secrets.token_hex(12) + '.png')
    try:
        with pending.open('xb') as target:
            os.chmod(pending, 0o600)
            target.write(data)
            target.flush()
            os.fsync(target.fileno())
        os.replace(pending, destination)
    finally:
        pending.unlink(missing_ok=True)
    set_settings({'branding_logo_active':'1', 'branding_logo_revision':secrets.token_hex(8)})


def register_branding(app):
    # Allow normal routing to this endpoint, but enforce administrator-only
    # privileges within the view, even if the staff middleware is permissive.
    try:
        from . import user_management
        user_management.GENERAL_ENDPOINTS.add('branding_settings')
        if hasattr(user_management, 'PREAUTH_ENDPOINTS'):
            user_management.PREAUTH_ENDPOINTS.update(('branding_logo', 'branding_theme_css'))
    except (ImportError, AttributeError):
        # Missing permission infrastructure is handled by _admin_only.
        pass

    @app.context_processor
    def branding_globals():
        primary = _saved_primary()
        return {
            'branding_logo_url': _logo_url(),
            'branding_theme_version': primary[1:],
            'branding_primary_colour': primary,
            'branding_company_name': company_name(),
        }

    @app.get('/portal-brand/logo.png')
    def branding_logo():
        if not _logo_active():
            abort(404)
        response = send_file(_brand_dir()/'logo.png', mimetype='image/png', conditional=True)
        response.headers['X-Content-Type-Options'] = 'nosniff'
        return response

    @app.get('/portal-brand/theme.css')
    def branding_theme_css():
        response = make_response(_safe_css(_saved_primary()))
        response.mimetype = 'text/css'
        response.headers['X-Content-Type-Options'] = 'nosniff'
        return response

    @app.route('/admin/branding', methods=['GET','POST'])
    @admin_required
    def branding_settings():
        _admin_only()
        if request.method == 'POST':
            csrf_check()
            action = request.form.get('action', '')
            try:
                if action == 'save_company_name':
                    name = validate_company_name(request.form.get('company_name', ''))
                    set_settings({'branding_company_name': name})
                    flash('Company name saved for client-facing pages and invitations.', 'success')
                elif action == 'save_preset':
                    preset = request.form.get('preset', '').strip()
                    selected = THEME_BY_KEY.get(preset)
                    if not selected:
                        raise ValueError('Select one of the displayed Appearance themes.')
                    name, colour = selected
                    set_settings({'branding_primary_colour': colour})
                    flash(f'{name} theme applied to staff and client pages.', 'success')
                elif action == 'upload_logo':
                    _save_logo(_validated_logo(request.files.get('logo')))
                    flash('Portal logo updated for both staff and clients.', 'success')
                elif action == 'reset_logo':
                    set_settings({'branding_logo_active':'0', 'branding_logo_revision':secrets.token_hex(8)})
                    flash('Original portal logo restored.', 'success')
                elif action == 'reset_colour':
                    set_settings({'branding_primary_colour':DEFAULT_PRIMARY})
                    flash('Default blue theme restored.', 'success')
                else:
                    raise ValueError('Unrecognized branding action.')
            except ValueError as exc:
                flash(str(exc), 'error')
            return redirect(url_for('branding_settings'))
        primary = _saved_primary()
        selected_key = THEME_BY_COLOUR.get(primary)
        return render_template(
            'branding_settings.html',
            logo_is_custom=_logo_active(),
            primary=primary,
            default_primary=DEFAULT_PRIMARY,
            presets=THEME_PRESETS,
            selected_key=selected_key,
            selected_name=THEME_BY_KEY[selected_key][0] if selected_key else None,
        )
