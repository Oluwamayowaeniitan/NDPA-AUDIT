# Project author: Oluwamayowa

"""Assignment statuses, Excel audit register, and assignment reopening."""

import io
import os
import re
import secrets
import zipfile
from pathlib import Path
from email.message import EmailMessage
from datetime import date, datetime, timezone
from xml.sax.saxutils import escape
from zoneinfo import ZoneInfo

from flask import (
    abort, current_app, flash, redirect,
    request, send_file, url_for
)

from .db import get_db, setting, utcnow
from .security import admin_required, csrf_check
from .mailer import smtp_send
from .branding import company_name
from .views import archive_payloads, public_link

LAGOS = ZoneInfo('Africa/Lagos')


def as_lagos(value):
    if not value:
        return None
    stamp = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return stamp.astimezone(LAGOS)


def audit_status(task, today=None):
    if task['status'] == 'submitted':
        return 'Submitted'

    today = today or datetime.now(LAGOS).date()
    due = (task['due_date'] or '').strip()

    if due:
        try:
            if date.fromisoformat(due) < today:
                return 'Overdue'
        except ValueError:
            pass

    return 'On Going'


def xml_safe(value):
    text = str(value if value is not None else '')
    text = ''.join(
        ch for ch in text
        if ch in '\t\n\r' or ord(ch) >= 32
    )
    return escape(
        text[:32767],
        {'"': '&quot;', "'": '&apos;'}
    )


def audit_export_bytes(rows):
    """Generate the administrator's Excel audit register."""
    headers = (
        'Assignment ID',
        'Organization',
        'Contact person',
        'Contact email',
        'Department / role',
        'Status',
        'Date assigned (WAT)',
        'Submission deadline',
        'Date submitted (WAT)',
        'Email reminders'
    )

    columns = 'ABCDEFGHIJ'
    widths = (17, 33, 27, 35, 25, 17, 25, 23, 25, 19)

    def cell(col, number, value, style=0):
        value = xml_safe(value)
        return (
            f'<c r="{col}{number}" s="{style}" t="inlineStr">'
            f'<is><t xml:space="preserve">{value}</t></is></c>'
        )

    data_rows = []

    for entry in rows:
        status = audit_status(entry)
        created = as_lagos(entry['created_at'])
        submitted = as_lagos(entry['submitted_at'])

        data_rows.append((
            entry['id'],
            entry['organization'],
            entry['client_name'],
            entry['client_email'],
            entry['contact_role'],
            status,
            created.strftime('%Y-%m-%d %H:%M') if created else '',
            entry['due_date'] or '',
            submitted.strftime('%Y-%m-%d %H:%M') if submitted else '',
            'On' if (
                entry['reminders_enabled']
                and status != 'Submitted'
            ) else 'Off'
        ))

    sheet_rows = [
        '<row r="1" ht="32" customHeight="1">' +
        cell(
            'A', 1,
            'NDPA Technical Audit Portal — Client Audit Register',
            1
        ) + '</row>',

        '<row r="2">' +
        cell(
            'A', 2,
            'All dates and times use Lagos, Nigeria (WAT / UTC+1).',
            4
        ) + '</row>',

        '<row r="4" ht="27" customHeight="1">' +
        ''.join(
            cell(col, 4, label, 2)
            for col, label in zip(columns, headers)
        ) + '</row>'
    ]

    for number, values in enumerate(data_rows, start=5):
        cells = []

        for i, (col, value) in enumerate(zip(columns, values)):
            style = 3 if number % 2 == 0 else 0

            if i == 5:
                style = {
                    'Submitted': 5,
                    'Overdue': 6
                }.get(value, 7)

            cells.append(cell(col, number, value, style))

        sheet_rows.append(
            f'<row r="{number}" ht="22" customHeight="1">' +
            ''.join(cells) +
            '</row>'
        )

    max_row = max(4, len(data_rows) + 4)

    cols = ''.join(
        f'<col min="{i}" max="{i}" width="{width}" customWidth="1"/>'
        for i, width in enumerate(widths, start=1)
    )

    sheet = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f'<dimension ref="A1:J{max_row}"/>'
        '<sheetViews><sheetView workbookViewId="0">'
        '<pane ySplit="4" topLeftCell="A5" '
        'activePane="bottomLeft" state="frozen"/>'
        '</sheetView></sheetViews>'
        f'<cols>{cols}</cols>'
        f'<sheetData>{"".join(sheet_rows)}</sheetData>'
        f'<autoFilter ref="A4:J{max_row}"/>'
        '<mergeCells count="2">'
        '<mergeCell ref="A1:J1"/>'
        '<mergeCell ref="A2:J2"/>'
        '</mergeCells>'
        '</worksheet>'
    )

    styles = '''<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
<fonts count="3">
 <font><sz val="11"/><name val="Aptos"/></font>
 <font><b/><sz val="16"/><color rgb="FFFFFFFF"/><name val="Aptos Display"/></font>
 <font><b/><sz val="11"/><color rgb="FFFFFFFF"/><name val="Aptos"/></font>
</fonts>
<fills count="7">
 <fill><patternFill patternType="none"/></fill>
 <fill><patternFill patternType="gray125"/></fill>
 <fill><patternFill patternType="solid"><fgColor rgb="FF194F82"/><bgColor indexed="64"/></patternFill></fill>
 <fill><patternFill patternType="solid"><fgColor rgb="FF276FB1"/><bgColor indexed="64"/></patternFill></fill>
 <fill><patternFill patternType="solid"><fgColor rgb="FFF0F5FB"/><bgColor indexed="64"/></patternFill></fill>
 <fill><patternFill patternType="solid"><fgColor rgb="FFE4F3EC"/><bgColor indexed="64"/></patternFill></fill>
 <fill><patternFill patternType="solid"><fgColor rgb="FFFFE8E8"/><bgColor indexed="64"/></patternFill></fill>
</fills>
<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>
<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>
<cellXfs count="8">
 <xf fontId="0" fillId="0" borderId="0" xfId="0"/>
 <xf fontId="1" fillId="2" borderId="0" xfId="0" applyFill="1"/>
 <xf fontId="2" fillId="3" borderId="0" xfId="0" applyFill="1"/>
 <xf fontId="0" fillId="4" borderId="0" xfId="0" applyFill="1"/>
 <xf fontId="0" fillId="0" borderId="0" xfId="0"/>
 <xf fontId="0" fillId="5" borderId="0" xfId="0" applyFill="1"/>
 <xf fontId="0" fillId="6" borderId="0" xfId="0" applyFill="1"/>
 <xf fontId="0" fillId="4" borderId="0" xfId="0" applyFill="1"/>
</cellXfs>
<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles>
</styleSheet>'''

    content_types = '''<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
 <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
 <Default Extension="xml" ContentType="application/xml"/>
 <Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>
 <Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>
 <Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>
</Types>'''

    package_rels = '''<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
 <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>
</Relationships>'''

    workbook = '''<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"
 xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
 <sheets><sheet name="Audit Register" sheetId="1" r:id="rId1"/></sheets>
</workbook>'''

    workbook_rels = '''<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
 <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>
 <Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>
</Relationships>'''

    result = io.BytesIO()

    with zipfile.ZipFile(
        result, 'w', compression=zipfile.ZIP_DEFLATED
    ) as archive:
        for path, data in (
            ('[Content_Types].xml', content_types),
            ('_rels/.rels', package_rels),
            ('xl/workbook.xml', workbook),
            ('xl/_rels/workbook.xml.rels', workbook_rels),
            ('xl/styles.xml', styles),
            ('xl/worksheets/sheet1.xml', sheet),
        ):
            archive.writestr(path, data.encode('utf-8'))

    return result.getvalue()


# Revision history table, created when the application starts.
REOPEN_SCHEMA = """
CREATE TABLE IF NOT EXISTS reopen_history (
    id INTEGER PRIMARY KEY,
    task_id INTEGER NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    reopened_at TEXT NOT NULL,
    previous_submitted_at TEXT NOT NULL,
    previous_deadline TEXT NOT NULL DEFAULT '',
    new_deadline TEXT NOT NULL,
    reason TEXT NOT NULL,
    archive_key TEXT NOT NULL UNIQUE,
    notification_status TEXT NOT NULL DEFAULT 'pending',
    notification_error TEXT NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_reopen_history_task
ON reopen_history(task_id, id);
"""


def lagos_today():
    return datetime.now(LAGOS).date().isoformat()


def reopening_history(task_id):
    return get_db().execute('''
        SELECT * FROM reopen_history
        WHERE task_id=?
        ORDER BY id DESC
    ''', (task_id,)).fetchall()


def latest_reopening(task):
    if task['status'] != 'draft':
        return None

    return get_db().execute('''
        SELECT * FROM reopen_history
        WHERE task_id=?
        ORDER BY id DESC
        LIMIT 1
    ''', (task['id'],)).fetchone()


def archive_location(task_id, archive_key):
    if not re.fullmatch(r'[0-9a-f]{32}', archive_key):
        abort(404)

    return (
        Path(current_app.config['DATABASE']).parent
        / 'archives'
        / str(task_id)
        / archive_key
    )


def notify_reopened(task, reason, due_date):
    sender = setting('smtp_sender').strip()

    if not sender:
        raise RuntimeError(
            'SMTP sender not configured in Admin Settings.'
        )

    msg = EmailMessage()
    msg['From'] = sender
    msg['To'] = task['client_email']
    msg['Subject'] = (
        'NDPA assessment reopened - ' +
        task['organization'][:90]
    )

    reply_to = setting('reply_to_email').strip()
    if reply_to:
        msg['Reply-To'] = reply_to

    msg.set_content(
        f"Hello {task['client_name']},\n\n"
        "Your NDPA Technical Audit Questionnaire has been reopened "
        "so you can make corrections or add supporting evidence.\n\n"
        f"Requested corrections / additions:\n{reason}\n\n"
        f"New expected submission date: {due_date}\n"
        f"Use your original private questionnaire link: "
        f"{public_link(task)}\n\n"
        "Your saved responses and supporting files remain available. "
        "Review and submit the questionnaire again after making "
        "the changes.\n\n"
        f"Regards,\n{company_name()} Team\n"
    )

    smtp_send(msg)


def record_reopen_email(event_id, task, reason, due_date):
    db = get_db()

    try:
        notify_reopened(task, reason, due_date)
    except Exception as exc:
        current_app.logger.exception(
            'Reopen notification failed for task %s',
            task['id']
        )
        db.execute('''
            UPDATE reopen_history
            SET notification_status='failed',
                notification_error=?
            WHERE id=?
        ''', (str(exc)[:500], event_id))
        db.commit()
        return False, str(exc)

    db.execute('''
        UPDATE reopen_history
        SET notification_status='sent',
            notification_error=''
        WHERE id=?
    ''', (event_id,))
    db.commit()

    return True, ''


def register_portal_updates(app):
    # Automatically create the new table without affecting existing records.
    with app.app_context():
        db = get_db()
        db.executescript(REOPEN_SCHEMA)
        db.commit()

    @app.before_request
    def protect_client_contact_details():
        if request.endpoint == 'client_details':
            abort(403)

    @app.context_processor
    def status_helper():
        return {
            'audit_status': audit_status,
            'reopening_history': reopening_history,
            'latest_reopening': latest_reopening,
            'lagos_today': lagos_today
        }

    @app.get('/admin/audits/export.xlsx')
    @admin_required
    def admin_export_audits():
        rows = get_db().execute('''
            SELECT
                id, organization, client_name, client_email,
                contact_role, status, created_at, due_date,
                submitted_at, reminders_enabled
            FROM tasks
            WHERE deleted_at IS NULL
            ORDER BY id DESC
        ''').fetchall()

        payload = audit_export_bytes(rows)

        filename = (
            'NDPA_Audit_Register_' +
            datetime.now(LAGOS).strftime('%Y-%m-%d') +
            '.xlsx'
        )

        return send_file(
            io.BytesIO(payload),
            as_attachment=True,
            download_name=filename,
            mimetype=(
                'application/vnd.openxmlformats-officedocument.'
                'spreadsheetml.sheet'
            )
        )

    @app.post('/admin/tasks/<int:task_id>/reopen')
    @admin_required
    def admin_reopen_task(task_id):
        csrf_check()
        db = get_db()

        reason = request.form.get('reason', '').strip()
        due = request.form.get('due_date', '').strip()
        notify = request.form.get('notify_client') == 'on'

        try:
            valid_deadline = (
                date.fromisoformat(due) >=
                datetime.now(LAGOS).date()
            )
        except ValueError:
            valid_deadline = False

        if not valid_deadline:
            flash(
                'Choose a new deadline of today or later '
                '(Lagos time).',
                'error'
            )
            return redirect(
                url_for('admin_task', task_id=task_id)
            )

        if len(reason) < 3 or len(reason) > 1200:
            flash(
                'Enter a correction request between 3 and '
                '1,200 characters.',
                'error'
            )
            return redirect(
                url_for('admin_task', task_id=task_id)
            )

        db.execute('BEGIN IMMEDIATE')

        task = db.execute('''
            SELECT * FROM tasks
            WHERE id=? AND deleted_at IS NULL
        ''', (task_id,)).fetchone()

        if not task:
            db.rollback()
            abort(404)

        if task['status'] != 'submitted':
            db.rollback()
            flash(
                'Only submitted assignments can be reopened.',
                'error'
            )
            return redirect(
                url_for('admin_task', task_id=task_id)
            )

        archive_key = secrets.token_hex(16)
        archive_dir = archive_location(task_id, archive_key)

        try:
            # Preserve the complete previous submission.
            excel_data, zip_data = archive_payloads(task)

            archive_dir.mkdir(
                mode=0o700,
                parents=True,
                exist_ok=False
            )

            for filename, payload in (
                ('submission.xlsx', excel_data),
                ('supporting_evidence.zip', zip_data),
            ):
                archive_file = archive_dir / filename

                with archive_file.open('xb') as stream:
                    stream.write(payload)

                os.chmod(archive_file, 0o600)

            now = utcnow()

            cur = db.execute('''
                INSERT INTO reopen_history(
                    task_id,
                    reopened_at,
                    previous_submitted_at,
                    previous_deadline,
                    new_deadline,
                    reason,
                    archive_key,
                    notification_status
                )
                VALUES(?,?,?,?,?,?,?,?)
            ''', (
                task_id,
                now,
                task['submitted_at'] or now,
                task['due_date'] or '',
                due,
                reason,
                archive_key,
                'pending' if notify else 'not_requested'
            ))

            changed = db.execute('''
                UPDATE tasks
                SET
                    status='draft',
                    submitted_at=NULL,
                    due_date=?,
                    updated_at=?,
                    email_status='not_sent',
                    email_error='',
                    emailed_at=NULL,
                    reminders_enabled=0
                WHERE id=?
                  AND status='submitted'
                  AND deleted_at IS NULL
            ''', (
                due, now, task_id
            ))

            if changed.rowcount != 1:
                raise RuntimeError(
                    'The assignment changed while reopening.'
                )

            # Prevent a reminder on the reopening day.
            db.execute('''
                INSERT OR IGNORE INTO reminder_log(
                    task_id, day, status, attempted_at
                )
                VALUES(?, ?, 'skipped_reopened', ?)
            ''', (
                task_id, lagos_today(), now
            ))

            db.commit()

        except Exception:
            db.rollback()
            current_app.logger.exception(
                'Could not reopen task %s', task_id
            )

            flash(
                'Reopening failed; the submitted assignment '
                'remains unchanged.',
                'error'
            )
            return redirect(
                url_for('admin_task', task_id=task_id)
            )

        # An SMTP error does not undo a successful reopening.
        if notify:
            ok, error = record_reopen_email(
                cur.lastrowid, task, reason, due
            )

            if ok:
                flash(
                    'Assignment reopened. The client was emailed '
                    'the correction request.',
                    'success'
                )
            else:
                flash(
                    'Assignment reopened, but the email failed. '
                    'Copy and share the private link. '
                    'Email error: ' + error[:180],
                    'error'
                )
        else:
            flash(
                'Assignment reopened. Send the original '
                'private link to the client.',
                'success'
            )

        return redirect(
            url_for('admin_task', task_id=task_id)
        )

    @app.post(
        '/admin/tasks/<int:task_id>/reopen/'
        '<int:event_id>/notify'
    )
    @admin_required
    def admin_reopen_notify(task_id, event_id):
        csrf_check()
        db = get_db()

        task = db.execute('''
            SELECT * FROM tasks
            WHERE id=? AND deleted_at IS NULL
        ''', (task_id,)).fetchone()

        event = db.execute('''
            SELECT * FROM reopen_history
            WHERE id=? AND task_id=?
        ''', (
            event_id, task_id
        )).fetchone()

        if not task or not event:
            abort(404)

        latest = latest_reopening(task)

        if (
            task['status'] != 'draft'
            or not latest
            or latest['id'] != event_id
        ):
            flash(
                'The request is no longer an active reopening.',
                'error'
            )
        else:
            ok, error = record_reopen_email(
                event_id,
                task,
                event['reason'],
                event['new_deadline']
            )

            flash(
                'Client notified.'
                if ok else 'Email failed: ' + error[:180],
                'success' if ok else 'error'
            )

        return redirect(
            url_for('admin_task', task_id=task_id)
        )

    @app.get(
        '/admin/tasks/<int:task_id>/reopen/'
        '<int:event_id>/archive/<kind>'
    )
    @admin_required
    def admin_reopen_archive(task_id, event_id, kind):
        if kind not in ('excel', 'evidence'):
            abort(404)

        db = get_db()

        task = db.execute('''
            SELECT status FROM tasks
            WHERE id=? AND deleted_at IS NULL
        ''', (task_id,)).fetchone()

        if not task:
            abort(404)

        # Archived responses remain unavailable
        # while a reopened assignment is in draft.
        if task['status'] != 'submitted':
            abort(403)

        event = db.execute('''
            SELECT archive_key FROM reopen_history
            WHERE id=? AND task_id=?
        ''', (
            event_id, task_id
        )).fetchone()

        if not event:
            abort(404)

        filename = (
            'submission.xlsx'
            if kind == 'excel'
            else 'supporting_evidence.zip'
        )

        archive_file = (
            archive_location(task_id, event['archive_key'])
            / filename
        )

        if not archive_file.is_file():
            abort(404)

        extension = 'xlsx' if kind == 'excel' else 'zip'

        return send_file(
            archive_file,
            as_attachment=True,
            download_name=(
                f'NDPA_Assignment_{task_id}_'
                f'Revision_{event_id}.{extension}'
            )
        )

