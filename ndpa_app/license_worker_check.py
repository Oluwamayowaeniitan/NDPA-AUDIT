"""Fail-closed preflight for scheduled NDPA background jobs.
Project author: Oluwamayowa.

Use as systemd ExecStartPre on reminder workers so expired/trial-blocked
installations do not continue sending scheduled questionnaires or emails.
"""
import sys


def main():
    from . import create_app
    from .licensing import _verification
    app=create_app()
    with app.app_context():
        payload,reason=_verification()
        if payload is None:
            print('NDPA licensing: scheduled job blocked ('+reason+')',file=sys.stderr)
            return 1
    return 0

if __name__=='__main__':
    sys.exit(main())
