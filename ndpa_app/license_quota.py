"""NDPA licensing: permanent, database-enforced quotas for real admins/staff_access/tasks schema.

Author: Oluwamayowa. Signed entitlements alone set quotas; browser inputs never do.
The canonical tables are NOT modified, and existing workspaces are never deleted.
"""

import sqlite3

TRIGGER_NAMES = (
    'ndpa_license_users_insert', 'ndpa_license_users_enable',
    'ndpa_license_staff_enable', 'ndpa_license_staff_insert',
    'ndpa_license_workspace_insert', 'ndpa_license_workspace_restore',
)


def _columns(db, table):
    return {r[1] for r in db.execute('PRAGMA table_info("' + table + '")')}


def _schema(db):
    tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if not {'admins', 'staff_access', 'tasks'} <= tables:
        raise ValueError('This NDPA build requires admins, staff_access and tasks')
    a, s, t = (_columns(db, name) for name in ('admins', 'staff_access', 'tasks'))
    if not {'id', 'username'} <= a or not {'admin_id', 'is_active'} <= s or 'id' not in t:
        raise ValueError('NDPA staff or workspace schema has changed; review quota adapter')
    return a, s, t


def _user_predicate(a):
    return ('a.is_active=1 AND ' if 'is_active' in a else
            'a.disabled_at IS NULL AND ' if 'disabled_at' in a else '') + 'COALESCE(s.is_active,1)=1'


def _workspace_predicate(t):
    if 'deleted_at' in t:
        return 'deleted_at IS NULL'
    if 'is_deleted' in t:
        return 'COALESCE(is_deleted,0)=0'
    return '1=1'


def counts(db):
    a, s, t = _schema(db)
    predicate = _user_predicate(a)
    user_count = db.execute('SELECT COUNT(DISTINCT a.id) FROM admins a '
                            'LEFT JOIN staff_access s ON s.admin_id=a.id '
                            'WHERE ' + predicate).fetchone()[0]
    work_count = db.execute('SELECT COUNT(*) FROM tasks WHERE ' + _workspace_predicate(t)).fetchone()[0]
    return {'users': int(user_count), 'workspaces': int(work_count)}


def enforce_limits(db, entitlement):
    """Atomic quota upgrade/downgrade; replace *only* our known prior triggers.

    This is called after cryptographic validation of a signed entitlement.
    The SQLite changes persist even if Flask's licensing hook is later paused.
    """
    a, s, t = _schema(db)
    users = entitlement.get('max_users')
    workspaces = entitlement.get('max_workspaces')
    if type(users) is not int or type(workspaces) is not int or users < 1 or workspaces < 1:
        raise ValueError('Invalid licensed quotas')

    current = counts(db)
    if current['users'] > users or current['workspaces'] > workspaces:
        raise ValueError('Existing user/workspace usage exceeds signed allocation; records preserved')

    db.execute('SAVEPOINT ndpa_license_limit_update')
    try:
        db.execute('''CREATE TABLE IF NOT EXISTS licensing_limits (
           id INTEGER PRIMARY KEY CHECK(id=1),
           max_users INTEGER NOT NULL CHECK(max_users>=1),
           max_workspaces INTEGER NOT NULL CHECK(max_workspaces>=1))''')
        db.execute('''INSERT OR IGNORE INTO licensing_limits(id,max_users,max_workspaces)
                      VALUES(1,2147483647,2147483647)''')
        existing = {r[0] for r in db.execute(
            "SELECT name FROM sqlite_master WHERE type='trigger' AND name LIKE 'ndpa_license_%'")}
        unrecognized = existing - set(TRIGGER_NAMES)
        if unrecognized:
            raise ValueError('Unknown existing licensing triggers; manual review required: ' + ','.join(sorted(unrecognized)))
        for name in TRIGGER_NAMES:
            # Never touch other application's triggers or data.
            db.execute('DROP TRIGGER IF EXISTS "' + name + '"')

        pred = _user_predicate(a)
        count_users = ('(SELECT COUNT(DISTINCT a.id) FROM admins a LEFT JOIN staff_access s '
                       'ON s.admin_id=a.id WHERE ' + pred + ')')
        others_users = ('(SELECT COUNT(DISTINCT a.id) FROM admins a LEFT JOIN staff_access s '
                        'ON s.admin_id=a.id WHERE ' + pred + ' AND a.id<>NEW.admin_id)')
        new_active = ('NEW.is_active=1' if 'is_active' in a else
                      'NEW.disabled_at IS NULL' if 'disabled_at' in a else '1=1')
        db.execute('''CREATE TRIGGER ndpa_license_users_insert BEFORE INSERT ON admins
        WHEN (''' + new_active + ''') AND ''' + count_users + ''' >=
             (SELECT max_users FROM licensing_limits WHERE id=1)
        BEGIN SELECT RAISE(ABORT,'Licensed user quota reached'); END''')
        if 'is_active' in a or 'disabled_at' in a:
            col = 'is_active' if 'is_active' in a else 'disabled_at'
            old_condition = 'OLD.is_active<>1 AND NEW.is_active=1' if col == 'is_active' else 'OLD.disabled_at IS NOT NULL AND NEW.disabled_at IS NULL'
            db.execute('''CREATE TRIGGER ndpa_license_users_enable BEFORE UPDATE OF ''' + col + ''' ON admins
            WHEN ''' + old_condition + ''' AND ''' + count_users + ''' >=
               (SELECT max_users FROM licensing_limits WHERE id=1)
            BEGIN SELECT RAISE(ABORT,'Licensed user quota reached'); END''')
        db.execute('''CREATE TRIGGER ndpa_license_staff_enable BEFORE UPDATE OF is_active ON staff_access
          WHEN OLD.is_active<>1 AND NEW.is_active=1 AND ''' + others_users + ''' >=
               (SELECT max_users FROM licensing_limits WHERE id=1)
          BEGIN SELECT RAISE(ABORT,'Licensed user quota reached'); END''')
        db.execute('''CREATE TRIGGER ndpa_license_staff_insert BEFORE INSERT ON staff_access
          WHEN NEW.is_active=1 AND ''' + others_users + ''' >=
               (SELECT max_users FROM licensing_limits WHERE id=1)
          BEGIN SELECT RAISE(ABORT,'Licensed user quota reached'); END''')
        wpred = _workspace_predicate(t)
        db.execute('''CREATE TRIGGER ndpa_license_workspace_insert BEFORE INSERT ON tasks
          WHEN (SELECT COUNT(*) FROM tasks WHERE ''' + wpred + ''') >=
               (SELECT max_workspaces FROM licensing_limits WHERE id=1)
          BEGIN SELECT RAISE(ABORT,'Licensed client workspace quota reached'); END''')
        if 'deleted_at' in t:
            db.execute('''CREATE TRIGGER ndpa_license_workspace_restore BEFORE UPDATE OF deleted_at ON tasks
              WHEN OLD.deleted_at IS NOT NULL AND NEW.deleted_at IS NULL AND
                   (SELECT COUNT(*) FROM tasks WHERE deleted_at IS NULL) >=
                   (SELECT max_workspaces FROM licensing_limits WHERE id=1)
              BEGIN SELECT RAISE(ABORT,'Licensed client workspace quota reached'); END''')
        elif 'is_deleted' in t:
            db.execute('''CREATE TRIGGER ndpa_license_workspace_restore BEFORE UPDATE OF is_deleted ON tasks
              WHEN OLD.is_deleted=1 AND NEW.is_deleted=0 AND
                   (SELECT COUNT(*) FROM tasks WHERE COALESCE(is_deleted,0)=0) >=
                   (SELECT max_workspaces FROM licensing_limits WHERE id=1)
              BEGIN SELECT RAISE(ABORT,'Licensed client workspace quota reached'); END''')
        db.execute('UPDATE licensing_limits SET max_users=?,max_workspaces=? WHERE id=1',(users,workspaces))
        db.execute('RELEASE SAVEPOINT ndpa_license_limit_update')
        db.commit()
    except BaseException:
        db.execute('ROLLBACK TO SAVEPOINT ndpa_license_limit_update')
        db.execute('RELEASE SAVEPOINT ndpa_license_limit_update')
        db.rollback()
        raise
