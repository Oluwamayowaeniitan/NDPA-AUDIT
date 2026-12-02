# Project author: Oluwamayowa
import hashlib
import secrets
from functools import wraps
from cryptography.fernet import Fernet
from flask import abort, current_app, redirect, request, session, url_for
from .db import get_db

def token_hash(token):
    return hashlib.sha256(token.encode('utf-8')).hexdigest()

def encrypt(text):
    return Fernet(current_app.config['ENCRYPTION_KEY']).encrypt(text.encode()).decode()

def decrypt(text):
    return Fernet(current_app.config['ENCRYPTION_KEY']).decrypt(text.encode()).decode()

def new_link_token():
    return secrets.token_urlsafe(32)

def csrf_check():
    supplied = request.headers.get('X-CSRF-Token') or request.form.get('csrf_token') or ''
    expected = session.get('csrf_token', '')
    if not expected or not secrets.compare_digest(supplied,expected):
        abort(400,'Expired form or invalid security token. Reload the page and try again.')

def admin_required(f):
    @wraps(f)
    def protected(*args,**kwargs):
        if not session.get('admin_id'):
            return redirect(url_for('admin_login'))
        row=get_db().execute('SELECT id FROM admins WHERE id=?',(session['admin_id'],)).fetchone()
        if row is None:
            session.clear()
            return redirect(url_for('admin_login'))
        return f(*args,**kwargs)
    return protected

def get_task_for_token(token):
    if not token or len(token)>150:
        abort(404)
    task=get_db().execute('SELECT * FROM tasks WHERE token_hash=?',(token_hash(token),)).fetchone()
    if not task or task['deleted_at'] is not None:
        abort(404)
    return task
