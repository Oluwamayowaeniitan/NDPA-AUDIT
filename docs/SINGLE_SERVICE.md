# NDPA Audit — One-service customer deployment

Author: Oluwamayowa

## Scope

This version uses **only one installed systemd service**, `ndpa-audit.service`. It starts a Python supervisor which maintains two child processes:

- Gunicorn: NDPA HTTP web application.
- Background worker: runs once per minute, checks the signed licensing entitlement, then invokes the application's existing `send_daily_reminders()` function when authorized.

The reminder function itself respects the administrator's `Africa/Lagos` reminder time, assignment eligibility and daily deduplication ledger. An interprocess file lock prevents a second worker from running concurrently for the same database. If either child process exits unexpectedly, the supervisor shuts down both and exits unsuccessfully so systemd restarts the single unit.

The supervisor does **not** create separate `.service` or `.timer` units. The obsolete reminder service/timer definitions are removed from the GitHub development branch. Do not enable old `ndpa-reminders.timer` on the same deployment.

## Clean Ubuntu 24.04 installation

Prerequisites: public GitHub access (or appropriate clone permissions), Linux root access, and port 3215 available. Never run this fresh-installer on an existing NDPA installation.

```bash
sudo apt update && sudo apt install -y git
sudo git clone --branch develop https://github.com/Oluwamayowaeniitan/ndpa-audit.git /opt/ndpa-audit
sudo bash /opt/ndpa-audit/scripts/install_ndpa.sh
```

The installer creates a unique secret key and Fernet encryption key, an SQLite database in `/var/lib/ndpa-audit`, the `ndpaaudit` user, a virtual environment and the single systemd service. It prompts for the initial administrator password **without requiring an email**. The first admin's role/permissions are created automatically.

**Initial administrator email and trial:** The first successful login opens the dashboard and immediately displays a required profile-email popup. The email entered there is saved to the built-in `admin` account's existing `staff_access.email` field, exactly the same field displayed under **Users**. No separate licensing-email field is created. After saving, NDPA sends that profile email to the existing central licensing API to register the seven-day trial. The trial clock starts only when the licensing server successfully accepts the registration. If the service is temporarily unavailable, the email remains saved in the Users profile and the administrator can retry registration. The login username and password remain unchanged.

Paid-license requests and OTP activation also use the built-in administrator's Users-profile email. Once a signed entitlement has been bound to an email, changing the profile email does not silently transfer that entitlement; the administrator must contact licensing support to change the registered owner email.

The app has a built-in trusted HTTPS publisher address; customers do not configure or install the separate licensing administration application.

The public landing page and administrator login remain available regardless of licence status. After successful authentication, the dashboard displays the first-login email prompt, trial-registration notice or licence-expiry notice as appropriate. Authenticated administrators can still reach the dashboard, Users, Settings and License & Subscription. Mutating operational actions remain blocked while the entitlement is missing, expired or invalid. The session-heartbeat endpoint is explicitly exempt from licence gating so normal scrolling and the 24-hour inactivity clock do not trigger a redirect.

The test server is accessible at `http://194.163.165.4:3215`. HTTP does not encrypt credentials or OTPs; use disposable credentials/data for testing, or connect via an SSH tunnel:

```powershell
ssh -N -L 8321:127.0.0.1:3215 root@194.163.165.4
```

Then use `http://127.0.0.1:8321/admin/login`. For real customer data, configure HTTPS before collecting credentials or questionnaires.

## Normal operations

```bash
sudo systemctl status ndpa-audit --no-pager
sudo systemctl restart ndpa-audit
sudo journalctl -u ndpa-audit -n 100 --no-pager
sudo ss -ltnp | grep 3215
```

There is no `ndpa-reminders.timer` in this deployment. The background worker is supervised by `ndpa-audit.service` and logs to that service's journal.

## Reminder prerequisites

Configure SMTP, sender, public base URL and Lagos reminder time in Settings. The service checks every minute, but only sends reminders when due and eligible. Sending reminders with no valid signed entitlement is blocked. Do not enter real production client addresses in a plain HTTP test deployment.

## Limitations and test scope

- This patch was constructed from the user-supplied source archive dated 2026-12-01; it has not been verified against live GitHub `main` or `develop` content.
- It does not change or deploy the private publisher's licence administration service.
- It does not alter existing paid licence data or database records on the production server.
- This patch has local static and isolated runner tests; new-server end-to-end testing (admin login, central trial registration, SMTP and all exports) is still required.
- **Do not copy this patch to the production server or merge to `main` until the staging test succeeds.**
