#!/usr/bin/env python3
# Project author: Oluwamayowa
"""Initial admin setup: python manage.py create-admin --username admin"""
import argparse
import getpass
import sys
from werkzeug.security import generate_password_hash
from ndpa_app import create_app
from ndpa_app.db import get_db, utcnow

parser=argparse.ArgumentParser()
sub=parser.add_subparsers(dest='command',required=True)
a=sub.add_parser('create-admin',help='Create admin account or reset an existing admin password')
a.add_argument('--username',default='admin')
sub.add_parser('init-db')
sub.add_parser('send-reminders',help='Send due daily reminders to clients with unfinished assignments')
args=parser.parse_args()
app=create_app()
with app.app_context():
    if args.command=='init-db':
        print('SQLite database initialized.')
    elif args.command=='send-reminders':
        from ndpa_app.mailer import send_daily_reminders
        print('Daily reminders:',send_daily_reminders())
    else:
        pw=getpass.getpass('New admin password (minimum 12 characters): ')
        confirm=getpass.getpass('Repeat password: ')
        if len(pw)<12 or pw!=confirm:
            sys.exit('Password must contain 12 or more characters and match its confirmation.')
        db=get_db()
        # A first administrator must have a role even when created *after*
        # the initial Flask bootstrap created staff_access. Email is optional;
        # it is collected after the first successful login and saved to Users.
        db.execute('INSERT INTO admins(username,password_hash,created_at) VALUES(?,?,?) ON CONFLICT(username) DO UPDATE SET password_hash=excluded.password_hash',(args.username,generate_password_hash(pw),utcnow()))
        admin=db.execute('SELECT id FROM admins WHERE username=?',(args.username,)).fetchone()
        # Never overwrite existing roles or permissions when resetting password.
        db.execute('''INSERT OR IGNORE INTO staff_access
            (admin_id,display_name,email,role,can_technical,can_car,
             is_active,session_version,updated_at)
            VALUES(?,?,'','administrator',1,1,1,1,?)''',
            (admin['id'],args.username,utcnow()))
        db.commit()
        print('Admin account ready:',args.username)
        print('After first login, enter the administrator email in the popup. It is saved in the existing Users profile.')
