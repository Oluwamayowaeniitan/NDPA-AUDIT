"""NDPA single-service runner: one systemd unit supervises web and reminders.

Project author: Oluwamayowa.

The reminder worker runs in its own process, never inside a Gunicorn request
worker. This avoids duplicate scheduled jobs when HTTP workers are restarted.
"""
from __future__ import annotations

import argparse
import fcntl
import logging
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

LOG = logging.getLogger('ndpa.runner')
CHECK_INTERVAL_SECONDS = 60
SHUTDOWN_GRACE_SECONDS = 15


def _log_setup():
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(name)s: %(message)s')


def _next_minute_delay(now=None):
    """Wake at next wall-clock minute, irrespective of server timezone."""
    now = time.time() if now is None else now
    return max(0.1, CHECK_INTERVAL_SECONDS - (now % CHECK_INTERVAL_SECONDS))


def run_reminder_worker(stop_requested=None):
    """Run each due reminder cycle at most once per minute, in one worker.

    This checks the signed entitlement on every cycle, including when there are
    no HTTP requests. The existing send_daily_reminders handles Lagos local
    time, the per-assignment/day ledger, and reminder eligibility.
    """
    import threading
    from . import create_app
    from .licensing import _verification

    stop = stop_requested or threading.Event()
    if stop_requested is None:
        signal.signal(signal.SIGTERM, lambda *_: stop.set())
        signal.signal(signal.SIGINT, lambda *_: stop.set())

    db_path = Path(os.environ.get('NDPA_DATABASE', '/var/lib/ndpa-audit/ndpa.sqlite3')).resolve()
    lock_path = db_path.parent / '.ndpa-reminders-worker.lock'
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open('a+b') as handle:
        os.fchmod(handle.fileno(), 0o600)
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            LOG.error('Another NDPA reminder worker already holds %s', lock_path)
            return 2
        app = create_app()
        # The app factory registers the shared workspace reminder sender.
        # An earlier import would keep the legacy Technical-only function.
        from .mailer import send_daily_reminders
        LOG.info('Reminders worker active; scheduling every minute (Lagos time handled by application)')
        last_reason = None
        while not stop.is_set():
            if stop.wait(_next_minute_delay()):
                break
            try:
                with app.app_context():
                    entitlement, reason = _verification()
                    if entitlement is None:
                        if reason != last_reason:
                            LOG.warning('Scheduled work suspended: entitlement %s', reason)
                        last_reason = reason
                        continue
                    last_reason = None
                    result = send_daily_reminders()
                    if result.get('sent') or result.get('failed'):
                        LOG.info('Reminder cycle: %s', result)
            except Exception:
                # A misconfigured SMTP account or a malformed reminder setting
                # must not take the web application offline or kill the scheduler.
                LOG.exception('Background reminder cycle failed; will retry next minute')
        LOG.info('Reminders worker stopped')
    return 0


def _terminate(children):
    """Stop all child process groups, and reap them before returning."""
    for child in children:
        if child.poll() is None:
            try:
                os.killpg(child.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
    deadline = time.monotonic() + SHUTDOWN_GRACE_SECONDS
    for child in children:
        if child.poll() is None:
            try:
                child.wait(timeout=max(0.0, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                pass
    for child in children:
        if child.poll() is None:
            LOG.error('Force stopping unresponsive process pid=%s', child.pid)
            try:
                os.killpg(child.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        child.wait()


def run_supervisor():
    """Maintain exactly one Gunicorn master and one background scheduler."""
    bind = os.environ.get('NDPA_BIND', '127.0.0.1:3215').strip()
    if not bind:
        raise ValueError('NDPA_BIND must not be empty')
    gunicorn = str(Path(sys.executable).with_name('gunicorn'))
    web = [gunicorn, '--workers', '1', '--threads', '4', '--timeout', '120',
           '--bind', bind, 'ndpa_app:create_app()']
    worker = [sys.executable, '-m', 'ndpa_app.runner', '--worker']
    stopping = False

    def _on_stop(signum, _frame):
        nonlocal stopping
        LOG.info('Received shutdown signal %s', signum)
        stopping = True

    signal.signal(signal.SIGTERM, _on_stop)
    signal.signal(signal.SIGINT, _on_stop)
    children = []
    try:
        for name, command in (('web', web), ('scheduler', worker)):
            if stopping:
                break
            child = subprocess.Popen(command, start_new_session=True)
            children.append(child)
            LOG.info('Started NDPA %s (pid=%s)', name, child.pid)
        while not stopping:
            for name, child in zip(('web', 'scheduler'), children):
                exit_code = child.poll()
                if exit_code is not None:
                    LOG.error('NDPA %s process exited unexpectedly (code=%s)', name, exit_code)
                    return 1
            time.sleep(0.25)
        return 0
    finally:
        _terminate(children)
        LOG.info('NDPA process supervisor stopped')


def main(argv=None):
    parser = argparse.ArgumentParser(description='NDPA Audit single-service application runner')
    parser.add_argument('--worker', action='store_true', help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    _log_setup()
    if args.worker:
        return run_reminder_worker()
    return run_supervisor()


if __name__ == '__main__':
    sys.exit(main())
