# Project author: Oluwamayowa
"""Small SQLite persistence layer. No database server is required."""
import sqlite3
from datetime import datetime, timezone
from flask import current_app, g

def utcnow():
    return datetime.now(timezone.utc).isoformat(timespec='seconds')

def get_db():
    if 'db' not in g:
        db = sqlite3.connect(current_app.config['DATABASE'], timeout=20)
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA foreign_keys=ON')
        db.execute('PRAGMA busy_timeout=20000')
        g.db = db
    return g.db

def close_db(exception=None):
    db = g.pop('db', None)
    if db is not None:
        db.close()

SCHEMA = '''
CREATE TABLE IF NOT EXISTS admins (
 id INTEGER PRIMARY KEY, username TEXT UNIQUE NOT NULL,
 password_hash TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS tasks (
 id INTEGER PRIMARY KEY, organization TEXT NOT NULL, client_name TEXT NOT NULL,
 client_email TEXT NOT NULL, contact_role TEXT NOT NULL DEFAULT '',
 token_hash TEXT UNIQUE NOT NULL, encrypted_token TEXT NOT NULL,
 created_at TEXT NOT NULL, updated_at TEXT NOT NULL, due_date TEXT NOT NULL DEFAULT '',
 submitted_at TEXT, status TEXT NOT NULL DEFAULT 'draft',
 email_status TEXT NOT NULL DEFAULT 'not_sent', email_error TEXT NOT NULL DEFAULT '',
 deleted_at TEXT, reminders_enabled INTEGER NOT NULL DEFAULT 1, emailed_at TEXT
);
CREATE TABLE IF NOT EXISTS responses (
 task_id INTEGER NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
 question_id TEXT NOT NULL, status TEXT NOT NULL DEFAULT '',
 notes TEXT NOT NULL DEFAULT '', updated_at TEXT NOT NULL,
 PRIMARY KEY(task_id, question_id)
);
CREATE TABLE IF NOT EXISTS attachments (
 id INTEGER PRIMARY KEY, task_id INTEGER NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
 question_id TEXT NOT NULL DEFAULT '', original_name TEXT NOT NULL,
 stored_name TEXT UNIQUE NOT NULL, size INTEGER NOT NULL,
 mime TEXT NOT NULL, uploaded_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_attachments_task ON attachments(task_id);
CREATE INDEX IF NOT EXISTS idx_tasks_status ON tasks(status);
CREATE TABLE IF NOT EXISTS custom_groups (
 id INTEGER PRIMARY KEY, tab TEXT NOT NULL CHECK(tab IN ('annex','clause')),
 name TEXT NOT NULL, created_at TEXT NOT NULL,
 UNIQUE(tab,name)
);
CREATE TABLE IF NOT EXISTS custom_questions (
 id TEXT PRIMARY KEY, tab TEXT NOT NULL, group_name TEXT NOT NULL,
 question TEXT NOT NULL, evidence TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS task_custom_questions (
 task_id INTEGER NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
 question_id TEXT NOT NULL REFERENCES custom_questions(id),
 PRIMARY KEY(task_id,question_id)
);
CREATE TABLE IF NOT EXISTS reminder_log (
 id INTEGER PRIMARY KEY,
 task_id INTEGER NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
 day TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'sending', error TEXT NOT NULL DEFAULT '',
 attempted_at TEXT NOT NULL, sent_at TEXT,
 UNIQUE(task_id,day)
);

'''

def init_db():
    db=get_db()
    db.executescript('PRAGMA journal_mode=WAL;'+SCHEMA)
    columns={r['name'] for r in db.execute('PRAGMA table_info(tasks)').fetchall()}
    for name,statement in (
        ('deleted_at', 'ALTER TABLE tasks ADD COLUMN deleted_at TEXT'),
        ('reminders_enabled', 'ALTER TABLE tasks ADD COLUMN reminders_enabled INTEGER NOT NULL DEFAULT 1'),
    ):
        if name not in columns: db.execute(statement)
    db.commit()

def setting(name, default=''):
    row=get_db().execute('SELECT value FROM settings WHERE key=?',(name,)).fetchone()
    return row['value'] if row else default

def set_settings(values):
    db=get_db()
    db.executemany('INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',list(values.items()))
    db.commit()
