# Installation Guide — Ubuntu 24.04 LTS

Follow these instructions to install **NDPA Audit Management Portal** on a new Ubuntu server and access it using your server's IP address and port `3215`.

The application does not require Nginx or a domain name for initial testing.

## Requirements

Before installation, ensure you have:

- An Ubuntu 24.04 LTS server with internet access.
- SSH access with `sudo` privileges.
- Access to the NDPA Audit GitHub repository.
- TCP port `3215` available for the application.

**Note:** Replace `<server-IP>` and `<ssh-username>` in the commands with your own server IP address and SSH username.

## Step 1 — Connect to your server

Open a terminal or Windows PowerShell and connect using SSH:

```bash
ssh <ssh-username>@<server-IP>
```

Enter your SSH password or authenticate with your SSH key.

All subsequent installation commands should be executed on the Ubuntu server.

## Step 2 — Install Git

Run:

```bash
sudo apt update
```

```bash
sudo apt install -y git
```

Git allows you to download the NDPA Audit application directly from GitHub.

Other required application dependencies will be installed automatically by the NDPA installer.

## Step 3 — Clone the NDPA Audit repository

Run:

```bash
sudo git clone --branch main --single-branch https://github.com/Oluwamayowaeniitan/NDPA-AUDIT.git /opt/ndpa-audit
```

This downloads the application into:

`/opt/ndpa-audit`

The `main` branch contains the stable release of the application.

## Step 4 — Run the installation script

Execute:

```bash
sudo bash /opt/ndpa-audit/scripts/install_ndpa.sh
```

The installation script automatically:

- Installs the necessary Python packages.
- Creates a Python virtual environment.
- Creates the application's database.
- Generates unique application security and encryption keys.
- Creates a dedicated Linux application user.
- Configures the web application and background email-reminder worker.
- Installs and starts the `ndpa-audit.service` systemd service.

### Creating your administrator password

During installation, you will be prompted to create a password for your initial administrator account.

The terminal will display:

```text
New admin password (minimum 12 characters):
Repeat password:
```

Enter a password containing at least **12 characters** and confirm it.

For security reasons, the password will not be displayed while you type.

Your initial administrator credentials will be:

- **Username:** `admin`
- **Password:** The password you just created.

An email address is not required during installation. You will provide it after your first successful login.

Once installation completes, the application should start automatically.

## Step 5 — Verify that NDPA Audit is running

Run:

```bash
sudo systemctl status ndpa-audit --no-pager
```

The service should display:

```text
Active: active (running)
```

NDPA Audit uses a single systemd service, `ndpa-audit.service`, which manages the web application and automatic email reminders.

No additional NDPA reminder service or timer needs to be installed.

## Step 6 — Allow access through port 3215

Check your firewall:

```bash
sudo ufw status
```

If UFW is active, allow TCP port `3215`:

```bash
sudo ufw allow 3215/tcp
```

If your hosting provider also uses a firewall, ensure TCP port `3215` is permitted.

## Step 7 — Access the application

Open your browser and visit:

```text
http://<server-IP>:3215
```

You can access the administrator login page directly at:

```text
http://<server-IP>:3215/admin/login
```

Sign in using:

- **Username:** `admin`
- **Password:** The administrator password created during installation.

### First login and trial activation

After your first successful login:

1. You will be taken to the administrator dashboard.
2. A popup will request your administrator email address.
3. Enter a valid email address that you control.
4. The email will be saved in your existing administrator profile under **Users**.
5. NDPA Audit will register your seven-day trial, subject to trial eligibility.
6. Once successfully registered, the application will be available for use.

The standard seven-day trial includes:

- **1 active staff user**
- **5 active client workspaces**

You can view your trial status and expiry date under **License & Subscription**.

The administrator email will also be used for future licence requests and paid-licence activation.

## Step 8 — Configure email notifications

Once logged in, navigate to **Settings**.

Configure your outgoing email service using the SMTP details supplied by your email provider.

Enter the appropriate information:

- SMTP hostname.
- SMTP port.
- SMTP username and password.
- Connection security.
- Sender email address.
- Reply-To email address.
- Public base URL.
- Daily email-reminder time.

For temporary IP-based testing, your public base URL can be:

```text
http://<server-IP>:3215
```

Save your settings and use the application's **Send Test Email** feature to verify email delivery.

SMTP configuration is necessary for features such as email OTP, client invitations, notifications and automatic reminders.

The application handles reminder scheduling using the `Africa/Lagos` timezone.

## Managing NDPA Audit

The following commands can be used to manage the application.

**Start the application:**

```bash
sudo systemctl start ndpa-audit
```

**Stop the application:**

```bash
sudo systemctl stop ndpa-audit
```

**Restart the application:**

```bash
sudo systemctl restart ndpa-audit
```

**Check the application status:**

```bash
sudo systemctl status ndpa-audit --no-pager
```

**View application logs:**

```bash
sudo journalctl -u ndpa-audit -n 100 --no-pager
```

All application processes, including background reminders, are managed through the same service.

## Updating an existing installation

You do not need to reinstall NDPA Audit whenever a new version is released.

**Before updating**, back up `/var/lib/ndpa-audit` and `/etc/ndpa-audit.env`. These contain the database, uploaded files, installation identity, licensing information and application configuration.

To update your existing installation, run:

```bash
sudo git -C /opt/ndpa-audit status --short
```

If there are no unexpected local changes, download the latest stable release:

```bash
sudo git -C /opt/ndpa-audit pull --ff-only origin main
```

Update Python dependencies:

```bash
sudo /opt/ndpa-audit/.venv/bin/python -m pip install -r /opt/ndpa-audit/requirements.txt
```

Restart the application:

```bash
sudo systemctl restart ndpa-audit
```

Confirm that it is running:

```bash
sudo systemctl status ndpa-audit --no-pager
```

Your database, existing questionnaires, supporting documents, administrator accounts and licensing identity should remain intact.

**Do not rerun the installation script for an existing deployment.** It is intended for new installations only.

## Security recommendation

Accessing NDPA Audit through an IP address using HTTP is suitable only for temporary testing with non-sensitive information.

Before using the application with real customer records, administrator passwords or email OTPs, configure a trusted HTTPS connection.

If you need encrypted access during initial testing without a domain, you can create an SSH tunnel from your computer:

```bash
ssh -N -L 8321:127.0.0.1:3215 <ssh-username>@<server-IP>
```

Then open:

```text
http://127.0.0.1:8321/admin/login
```

Keep the SSH connection open while using the application through the tunnel.
