# Project author: Oluwamayowa
"""Client and administrative routes for NDPA questionnaire assignments."""
import io
import re
import secrets
import sqlite3
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit
from flask import (abort, current_app, flash, jsonify, redirect, render_template,
                   request, send_file, session, url_for)
from werkzeug.security import check_password_hash
from .db import get_db, setting, set_settings, utcnow
from .security import admin_required, csrf_check, decrypt, encrypt, get_task_for_token, new_link_token, token_hash
from .excel import build_excel, build_evidence_zip
from .mailer import notify_submission, send_test_email
from .questionnaires import assignment_questionnaire, flatten, progress_for

STATUSES=('Yes','Partially','No','Not Applicable')

def single_line(value, limit):
    return ' '.join(str(value or '').replace('\x00','').split())[:limit]
ALLOWED_EXTENSIONS={'pdf','png','jpg','jpeg','webp','doc','docx','xls','xlsx','csv','txt','ppt','pptx','odt','ods','eml','zip'}


def get_evidence(task_id):
    return get_db().execute('SELECT * FROM attachments WHERE task_id=? ORDER BY question_id,id',(task_id,)).fetchall()

def get_replies(task_id):
    return get_db().execute('SELECT * FROM responses WHERE task_id=?',(task_id,)).fetchall()

def num_answered(task_id):
    pmarks=','.join('?' for _ in STATUSES)
    return get_db().execute('SELECT COUNT(*) AS n FROM responses WHERE task_id=? AND status IN ('+pmarks+')',(task_id,*STATUSES)).fetchone()['n']

def update_task(task_id,**values):
    if not values:return
    db=get_db()
    sql='UPDATE tasks SET '+', '.join(k+'=?' for k in values)+' WHERE id=?'
    db.execute(sql,(*values.values(),task_id));db.commit()

def questionnaire_context(task):
    responses={r['question_id']:dict(r) for r in get_replies(task['id'])}
    all_evidence={}
    for f in get_evidence(task['id']):
        all_evidence.setdefault(f['question_id'],[]).append(f)
    qs=assignment_questionnaire(task)
    pr=progress_for(task,qs,{key:row['status'] for key,row in responses.items()})
    return {'responses':responses,'evidence':all_evidence,'answered':pr['answered'],
            'total':pr['total'],'progress':pr,'questionnaire':qs}

def archive_payloads(task):
    answers=get_replies(task['id']); files=get_evidence(task['id'])
    return (build_excel(task,answers,files,assignment_questionnaire(task)['sheets']),
            build_evidence_zip(task,files))

def send_submission(task_id):
    db=get_db(); task=db.execute('SELECT * FROM tasks WHERE id=?',(task_id,)).fetchone()
    if not task or task['status']!='submitted':raise ValueError('Task has not been submitted.')
    try:
        excel,zipfile=archive_payloads(task)
        notify_submission(task,excel,zipfile)
        update_task(task_id,email_status='sent',email_error='',emailed_at=utcnow())
        return True,''
    except Exception as exc:
        current_app.logger.exception('Task %s submission notification failed',task_id)
        update_task(task_id,email_status='failed',email_error=str(exc)[:900])
        return False,str(exc)

def public_link(task):
    base=setting('public_base_url').strip().rstrip('/')
    if not base:base=request.url_root.rstrip('/')
    return base+url_for('client_home',token=decrypt(task['encrypted_token']))

def register_routes(app):
    @app.get('/')
    def index():
        return render_template('index.html')

    @app.get('/healthz')
    def healthz():
        return jsonify(ok=True, service='ndpa-audit-portal')

    @app.route('/admin/login',methods=['GET','POST'])
    def admin_login():
        if session.get('admin_id'):return redirect(url_for('admin_dashboard'))
        if request.method=='POST':
            csrf_check()
            username=request.form.get('username','').strip()
            password=request.form.get('password','')
            # Small in-process backoff; independent per IP for default single-worker deployment.
            ident=request.remote_addr or 'unknown'
            from time import monotonic
            attempts=app.extensions.setdefault('ndpa_login_attempts',{})
            recent=[t for t in attempts.get(ident,[]) if monotonic()-t<900]
            if len(recent)>=12:
                flash('Too many login attempts. Please try later.','error')
                return render_template('admin_login.html'),429
            row=get_db().execute('SELECT * FROM admins WHERE username=?',(username,)).fetchone()
            if row and check_password_hash(row['password_hash'],password):
                attempts.pop(ident,None)
                session.clear()
                session['admin_id']=row['id'];session['csrf_token']=secrets.token_urlsafe(32)
                session.permanent=True
                return redirect(url_for('admin_dashboard'))
            recent.append(monotonic());attempts[ident]=recent
            flash('Incorrect username or password.','error')
        return render_template('admin_login.html')

    @app.post('/admin/logout')
    @admin_required
    def admin_logout():
        csrf_check();session.clear();return redirect(url_for('admin_login'))

    @app.get('/admin')
    @admin_required
    def admin_dashboard():
        db=get_db()
        rows=db.execute('''SELECT t.*, COALESCE(SUM(CASE WHEN r.status IN ('Yes','Partially','No','Not Applicable') THEN 1 ELSE 0 END),0) AS answered,
             (SELECT COUNT(*) FROM attachments a WHERE a.task_id=t.id) AS file_count
             FROM tasks t LEFT JOIN responses r ON r.task_id=t.id
             WHERE t.deleted_at IS NULL
             GROUP BY t.id ORDER BY t.id DESC''').fetchall()
        progress_map={t['id']:progress_for(t) for t in rows}
        return render_template('admin_dashboard.html',tasks=rows,total=len(app.config['QUESTIONS']),
                               progress_map=progress_map,recipient=setting('notification_email'))

    @app.route('/admin/tasks/new',methods=['GET','POST'])
    @admin_required
    def admin_new_task():
        if request.method=='POST':
            csrf_check()
            organization=single_line(request.form.get('organization',''),180)
            person=single_line(request.form.get('client_name',''),150)
            email=request.form.get('client_email','').strip()[:250]
            role=single_line(request.form.get('contact_role',''),140)
            due=request.form.get('due_date','').strip()
            if not organization or not person or not re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+',email):
                flash('Organization, contact name and a valid contact email are required.','error')
            elif not due or not re.fullmatch(r'\d{4}-\d{2}-\d{2}',due):
                flash('Choose an expected submission date.','error')
            else:
                token=new_link_token();now=utcnow();db=get_db()
                cur=db.execute('''INSERT INTO tasks(organization,client_name,client_email,contact_role,token_hash,encrypted_token,created_at,updated_at,due_date)
                               VALUES(?,?,?,?,?,?,?,?,?)''',(organization,person,email,role,token_hash(token),encrypt(token),now,now,due))
                db.execute('INSERT INTO task_custom_questions(task_id,question_id) SELECT ?,id FROM custom_questions',(cur.lastrowid,))
                db.commit()
                flash('Client questionnaire created. Copy the unique link below.','success')
                return redirect(url_for('admin_task',task_id=cur.lastrowid))
        return render_template('admin_new_task.html')

    @app.get('/admin/tasks/<int:task_id>')
    @admin_required
    def admin_task(task_id):
        task=get_db().execute('SELECT * FROM tasks WHERE id=?',(task_id,)).fetchone()
        if task is None or task['deleted_at'] is not None:abort(404)
        qs=assignment_questionnaire(task);progress=progress_for(task,qs)
        # Draft answers and evidence are deliberately excluded from the admin view.
        ctx=questionnaire_context(task) if task['status']=='submitted' else {'responses':{},'evidence':{},'answered':progress['answered'],'total':progress['total']}
        return render_template('admin_task.html',task=task,link=public_link(task),
                               questionnaire=qs,progress=progress,**{k:v for k,v in ctx.items() if k not in ('questionnaire','progress')})

    @app.post('/admin/tasks/<int:task_id>/resend')
    @admin_required
    def admin_resend(task_id):
        csrf_check()
        task=get_db().execute('SELECT * FROM tasks WHERE id=?',(task_id,)).fetchone()
        if task is None or task['deleted_at'] is not None:abort(404)
        if task['status']!='submitted':
            flash('You can only email completed submissions.','error')
        else:
            ok,error=send_submission(task_id)
            flash('Excel and ZIP successfully emailed.' if ok else 'Delivery failed: '+error,'success' if ok else 'error')
        return redirect(url_for('admin_task',task_id=task_id))

    @app.get('/admin/tasks/<int:task_id>/export/<kind>')
    @admin_required
    def admin_download(task_id,kind):
        task=get_db().execute('SELECT * FROM tasks WHERE id=?',(task_id,)).fetchone()
        if task is None or task['deleted_at'] is not None:abort(404)
        if task['status']!='submitted':abort(403)
        if kind not in ('excel','evidence'):abort(404)
        if kind=='excel':
            content=build_excel(task,get_replies(task_id),get_evidence(task_id),assignment_questionnaire(task)['sheets'])
            return send_file(io.BytesIO(content),mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',as_attachment=True,download_name=f'NDPA_Response_{task_id}.xlsx')
        payload=build_evidence_zip(task,get_evidence(task_id))
        return send_file(io.BytesIO(payload),mimetype='application/zip',as_attachment=True,download_name=f'NDPA_Evidence_{task_id}.zip')

    @app.route('/admin/settings',methods=['GET','POST'])
    @admin_required
    def admin_settings():
        if request.method=='POST':
            csrf_check()
            base=request.form.get('public_base_url','').strip().rstrip('/')
            host=request.form.get('smtp_host','').strip()
            smtp_port=request.form.get('smtp_port','587').strip()
            recipient=request.form.get('notification_email','').strip()
            sender=request.form.get('smtp_sender','').strip()
            reply_to=request.form.get('reply_to_email','').strip()
            mode=request.form.get('smtp_security','starttls')
            if base and (urlsplit(base).scheme not in ('http','https') or not urlsplit(base).hostname or urlsplit(base).username or urlsplit(base).password or urlsplit(base).path not in ('','/') or urlsplit(base).query or urlsplit(base).fragment):
                flash('Public URL must be a full http:// or https:// URL.','error')
            elif mode not in ('starttls','ssl','none') or not smtp_port.isdigit() or not 1<=int(smtp_port)<=65535:
                flash('Invalid SMTP port or security option.','error')
            elif reply_to and not re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+',reply_to):
                flash('Enter a valid Reply-To email address.','error')
            elif any(('\r' in x or '\n' in x) for x in (recipient,sender,reply_to,base,host)):
                flash('Line breaks are not permitted in email or URL fields.','error')
            else:
                set_settings({
                    'public_base_url':base,
                    'notification_email':recipient,
                    'reply_to_email':reply_to,
                    'smtp_host':host,
                    'smtp_port':smtp_port,
                    'smtp_username':request.form.get('smtp_username','').strip(),
                    'smtp_sender':sender,
                    'smtp_security':mode,
                })
                new_password=request.form.get('smtp_password','')
                if new_password:set_settings({'smtp_password':encrypt(new_password)})
                flash('Settings saved.','success')
                return redirect(url_for('admin_settings'))
        keys=('public_base_url','notification_email','reply_to_email','smtp_host','smtp_port','smtp_username','smtp_sender','smtp_security')
        config={key:setting(key,'587' if key=='smtp_port' else 'starttls' if key=='smtp_security' else '') for key in keys}
        return render_template('admin_settings.html',settings=config,has_password=bool(setting('smtp_password')))

    @app.post('/admin/settings/test')
    @admin_required
    def admin_test_email():
        csrf_check()
        try:
            send_test_email();flash('Test email sent. Check the recipient inbox.','success')
        except Exception as exc:
            app.logger.exception('SMTP test failed')
            flash('Test email failed: '+str(exc)[:300],'error')
        return redirect(url_for('admin_settings'))

    @app.get('/c/<token>')
    def client_home(token):
        task=get_task_for_token(token)
        ctx=questionnaire_context(task)
        return render_template('client_home.html',task=task,token=token,**ctx)

    @app.post('/c/<token>/details')
    def client_details(token):
        csrf_check();task=get_task_for_token(token)
        if task['status']=='submitted':abort(403)
        values={
            'organization':single_line(request.form.get('organization',''),180),
            'client_name':single_line(request.form.get('client_name',''),150),
            'client_email':request.form.get('client_email','').strip()[:250],
            'contact_role':single_line(request.form.get('contact_role',''),140),
        }
        if not values['organization'] or not values['client_name'] or not re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+',values['client_email']):
            flash('Please provide the organization, name, and a valid email.','error')
        else:
            update_task(task['id'],**values,updated_at=utcnow())
            flash('Contact information saved.','success')
        return redirect(url_for('client_home',token=token))

    @app.get('/c/<token>/instructions')
    def client_instructions(token):
        task=get_task_for_token(token)
        return render_template('client_instructions.html',task=task,token=token,**questionnaire_context(task))

    @app.get('/c/<token>/form')
    def client_form(token):
        task=get_task_for_token(token)
        if task['status']=='submitted':return redirect(url_for('client_submitted',token=token))
        tab=request.args.get('tab','annex')
        if tab not in ('annex','clause'):tab='annex'
        sheet=next(s for s in assignment_questionnaire(task)['sheets'] if s['key']==tab)
        ctx=questionnaire_context(task)
        return render_template('client_form.html',task=task,token=token,tab=tab,sheet=sheet,**ctx)

    @app.post('/api/client/<token>/save')
    def api_save(token):
        csrf_check();task=get_task_for_token(token)
        if task['status']=='submitted':return jsonify(error='This questionnaire has already been submitted.'),409
        payload=request.get_json(silent=True)
        if not isinstance(payload,dict) or not isinstance(payload.get('answers'),dict):
            return jsonify(error='Invalid answer payload.'),400
        answers=payload['answers']
        qs=flatten(assignment_questionnaire(task)['sheets'])
        if len(answers)>len(qs):return jsonify(error='Too many questions supplied.'),400
        now=utcnow();db=get_db()
        updates=[]
        for qid,record in answers.items():
            if qid not in qs or not isinstance(record,dict):
                return jsonify(error='Unknown question in answer payload.'),400
            status=record.get('status','')
            notes=record.get('notes','')
            if status not in ('',*STATUSES) or not isinstance(notes,str) or len(notes)>4000:
                return jsonify(error='Invalid status or notes (4,000 character maximum).'),400
            updates.append((task['id'],qid,status,notes,now))
        db.executemany('''INSERT INTO responses(task_id,question_id,status,notes,updated_at)
                          VALUES(?,?,?,?,?) ON CONFLICT(task_id,question_id) DO UPDATE SET status=excluded.status,notes=excluded.notes,updated_at=excluded.updated_at''',updates)
        db.execute('UPDATE tasks SET updated_at=? WHERE id=?',(now,task['id']))
        db.commit()
        pr=progress_for(task)
        return jsonify(ok=True,answered=pr['answered'],total=pr['total'],saved_at=now,sections=pr['sections'])

    @app.post('/api/client/<token>/upload')
    def api_upload(token):
        csrf_check();task=get_task_for_token(token)
        if task['status']=='submitted':return jsonify(error='Submitted questionnaires cannot be changed.'),409
        qid=request.form.get('question_id','')
        if qid and qid not in flatten(assignment_questionnaire(task)['sheets']):return jsonify(error='Unknown question.'),400
        file=request.files.get('file')
        if file is None or not file.filename:return jsonify(error='Choose a file to upload.'),400
        original=Path(file.filename.replace('\\','/')).name.strip()[:180]
        ext=original.rsplit('.',1)[-1].lower() if '.' in original else ''
        if ext not in ALLOWED_EXTENSIONS:
            return jsonify(error='Unsupported evidence format. Use PDF, documents, spreadsheets, images, text or ZIP.'),400
        db=get_db()
        count=db.execute('SELECT COUNT(*) AS n,COALESCE(SUM(size),0) AS total FROM attachments WHERE task_id=?',(task['id'],)).fetchone()
        if count['n']>=150:return jsonify(error='Maximum 150 evidence files per questionnaire.'),400
        file_bytes=file.stream.read(app.config['PER_FILE_LIMIT']+1)
        if len(file_bytes)>app.config['PER_FILE_LIMIT']:
            return jsonify(error='File exceeds the per-file upload limit.'),413
        if not file_bytes:return jsonify(error='The selected file is empty.'),400
        if count['total']+len(file_bytes)>app.config['TOTAL_UPLOAD_LIMIT']:
            return jsonify(error='Evidence upload total has reached the limit. Remove a file or contact the auditor.'),413
        # Check basic magic bytes for common extensions, rejecting renamed scripts.
        if ext=='pdf' and not file_bytes.startswith(b'%PDF-'):
            return jsonify(error='The selected PDF does not have a valid PDF signature.'),400
        if ext in ('docx','xlsx','pptx','odt','ods','zip') and not file_bytes.startswith(b'PK'):
            return jsonify(error='The selected Office/ZIP document format appears invalid.'),400
        stored=secrets.token_hex(24)+'.'+ext
        folder=Path(app.config['UPLOAD_DIR'])/str(task['id'])
        folder.mkdir(parents=True,exist_ok=True,mode=0o700)
        path=folder/stored
        with path.open('xb') as dst:dst.write(file_bytes)
        path.chmod(0o600)
        try:
            now=utcnow()
            cur=db.execute('INSERT INTO attachments(task_id,question_id,original_name,stored_name,size,mime,uploaded_at) VALUES(?,?,?,?,?,?,?)',
                          (task['id'],qid,original,stored,len(file_bytes),file.mimetype or 'application/octet-stream',now))
            db.execute('UPDATE tasks SET updated_at=? WHERE id=?',(now,task['id']))
            db.commit()
        except Exception:
            path.unlink(missing_ok=True)
            raise
        return jsonify(ok=True,id=cur.lastrowid,name=original,size=len(file_bytes))

    @app.post('/api/client/<token>/attachment/<int:file_id>/delete')
    def api_delete_attachment(token,file_id):
        csrf_check();task=get_task_for_token(token)
        if task['status']=='submitted':return jsonify(error='Submitted questionnaires cannot be changed.'),409
        db=get_db()
        row=db.execute('SELECT * FROM attachments WHERE id=? AND task_id=?',(file_id,task['id'])).fetchone()
        if row is None:return jsonify(error='Evidence file not found.'),404
        (Path(app.config['UPLOAD_DIR'])/str(task['id'])/row['stored_name']).unlink(missing_ok=True)
        db.execute('DELETE FROM attachments WHERE id=?',(file_id,))
        db.commit()
        return jsonify(ok=True)

    @app.post('/api/client/<token>/submit')
    def api_submit(token):
        csrf_check();task=get_task_for_token(token)
        if task['status']=='submitted':return jsonify(error='Already submitted.'),409
        db=get_db()
        answered={r['question_id'] for r in get_replies(task['id']) if r['status'] in STATUSES}
        missing=[qid for qid in flatten(assignment_questionnaire(task)['sheets']) if qid not in answered]
        if missing:
            return jsonify(error=f'Please answer all questions before submission. {len(missing)} unanswered.',missing=missing),422
        if session.get('reviewed_task_id') != task['id']:
            return jsonify(error='Review all responses on the Review page before final submission.'),422
        if not task['organization'] or not task['client_name'] or not task['client_email']:
            return jsonify(error='Organization and contact details are required.'),422
        now=utcnow()
        # Atomic transition guarantees one submission even if the client double-clicks.
        result=db.execute("UPDATE tasks SET status='submitted',submitted_at=?,updated_at=?,email_status='pending' WHERE id=? AND status='draft'",(now,now,task['id']))
        db.commit()
        if result.rowcount!=1:return jsonify(error='Already submitted.'),409
        session.pop('reviewed_task_id',None)
        ok,err=send_submission(task['id'])
        return jsonify(ok=True,email_status='sent' if ok else 'pending_admin_retry',redirect=url_for('client_submitted',token=token))

    @app.get('/c/<token>/review')
    def client_review(token):
        task=get_task_for_token(token)
        if task['status']=='submitted':return redirect(url_for('client_submitted',token=token))
        session['reviewed_task_id']=task['id']
        ctx=questionnaire_context(task)
        return render_template('client_review.html',task=task,token=token,**ctx)

    @app.post('/admin/tasks/<int:task_id>/due-date')
    @admin_required
    def admin_update_due_date(task_id):
        csrf_check();db=get_db()
        task=db.execute('SELECT * FROM tasks WHERE id=? AND deleted_at IS NULL',(task_id,)).fetchone()
        if task is None:abort(404)
        if task['status']=='submitted':
            flash('The submission deadline cannot be changed after submission.','error')
        else:
            due=request.form.get('due_date','').strip()
            try: datetime.strptime(due,'%Y-%m-%d')
            except ValueError:
                flash('Enter a valid expected submission date.','error')
            else:
                db.execute('UPDATE tasks SET due_date=? WHERE id=?',(due,task_id));db.commit()
                flash('Expected submission date updated.','success')
        return redirect(url_for('admin_task',task_id=task_id))

    @app.post('/admin/tasks/<int:task_id>/reminders')
    @admin_required
    def admin_toggle_reminders(task_id):
        csrf_check();db=get_db()
        task=db.execute('SELECT * FROM tasks WHERE id=? AND deleted_at IS NULL',(task_id,)).fetchone()
        if task is None:abort(404)
        new_value=0 if task['reminders_enabled'] else 1
        db.execute('UPDATE tasks SET reminders_enabled=? WHERE id=?',(new_value,task_id));db.commit()
        flash('Automatic email reminder '+('enabled.' if new_value else 'disabled.'),'success')
        return redirect(url_for('admin_task',task_id=task_id))

    @app.post('/admin/tasks/<int:task_id>/delete')
    @admin_required
    def admin_delete_task(task_id):
        csrf_check();db=get_db()
        result=db.execute('UPDATE tasks SET deleted_at=? WHERE id=? AND deleted_at IS NULL',
            (utcnow(),task_id));db.commit()
        if result.rowcount==0:abort(404)
        flash('Assignment moved to Deleted Items. Its client link is now disabled.','success')
        return redirect(url_for('admin_dashboard'))

    @app.get('/admin/deleted')
    @admin_required
    def admin_deleted():
        tasks=get_db().execute('SELECT * FROM tasks WHERE deleted_at IS NOT NULL ORDER BY deleted_at DESC').fetchall()
        return render_template('admin_deleted.html',tasks=tasks)

    @app.post('/admin/tasks/<int:task_id>/restore')
    @admin_required
    def admin_restore_task(task_id):
        csrf_check();db=get_db()
        result=db.execute('UPDATE tasks SET deleted_at=NULL WHERE id=? AND deleted_at IS NOT NULL',(task_id,))
        db.commit()
        if result.rowcount==0:abort(404)
        flash('Assignment restored. Its unique link is accessible again.','success')
        return redirect(url_for('admin_deleted'))

    @app.route('/admin/questions/new',methods=['GET','POST'])
    @admin_required
    def admin_new_question():
        db=get_db()
        if request.method=='POST':
            csrf_check()
            tab=request.form.get('tab','annex')
            kind=request.form.get('kind','question')
            group=single_line(request.form.get('group',''),140)
            name=single_line(request.form.get('name',''),2400)
            evidence=single_line(request.form.get('evidence',''),1800)
            if tab not in ('annex','clause') or kind not in ('question','section'):
                flash('Invalid checklist or item type.','error')
            elif kind=='section':
                if not name:
                    flash('Enter the name of the new section.','error')
                else:
                    try:
                        db.execute('INSERT INTO custom_groups(tab,name,created_at) VALUES(?,?,?)',
                            (tab,name[:140],utcnow()));db.commit()
                        flash('New section created. You can now add questions to it.','success')
                    except sqlite3.IntegrityError:
                        flash('That section already exists.','error')
            elif not group or not name:
                flash('Choose a section and enter the question.','error')
            else:
                sh=next(s for s in app.config['QUESTIONNAIRE']['sheets'] if s['key']==tab)
                valid_groups={g['name'] for g in sh['groups']}
                valid_groups.update(r['name'] for r in db.execute('SELECT name FROM custom_groups WHERE tab=?',(tab,)))
                if group not in valid_groups:
                    flash('Choose an existing section.','error')
                else:
                    qid='X-'+secrets.token_hex(8).upper()
                    db.execute('INSERT INTO custom_questions(id,tab,group_name,question,evidence,created_at) VALUES(?,?,?,?,?,?)',
                        (qid,tab,group,name,evidence,utcnow()))
                    if request.form.get('apply_existing')=='on':
                        db.execute('''INSERT OR IGNORE INTO task_custom_questions(task_id,question_id)
                            SELECT id,? FROM tasks WHERE status='draft' AND deleted_at IS NULL''',(qid,))
                    db.commit()
                    flash('Custom question added. New links will include it.','success')
            return redirect(url_for('admin_new_question'))
        groups={s['key']:[g['name'] for g in s['groups']] for s in app.config['QUESTIONNAIRE']['sheets']}
        for row in db.execute('SELECT tab,name FROM custom_groups ORDER BY id'):
            if row['name'] not in groups[row['tab']]:groups[row['tab']].append(row['name'])
        custom=db.execute('SELECT * FROM custom_questions ORDER BY rowid DESC').fetchall()
        return render_template('admin_new_question.html',groups=groups,custom=custom)

    @app.get('/c/<token>/submitted')
    def client_submitted(token):
        task=get_task_for_token(token)
        if task['status']!='submitted':return redirect(url_for('client_home',token=token))
        return render_template('client_submitted.html',task=task,token=token)
