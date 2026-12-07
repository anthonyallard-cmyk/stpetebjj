# St. Pete Brazilian Jiu-Jitsu — Plesk VPS Deployment Guide

## 1. Server & SSH Access

This site is hosted on the shared **Hostinger KVM8 Plesk VPS** (`AlmaLinux 9`, Plesk Obsidian).

| Field | Value |
|---|---|
| **IP / Hostname** | `93.127.216.24` (`srv1172988.hstgr.cloud`) |
| **SSH User** | `root` |
| **SSH Key (Windows)** | `C:/Users/antho/.ssh/llc_hostinger` |
| **SSH Config Aliases** | `hostinger-vps`, `tbw-prod`, `tampabusinesswebsites-prod`, `llc-hostinger` |
| **Plesk Panel** | `https://93.127.216.24:8443` |
| **Staging URL** | `https://stpetebjj.tampabusinesswebsites.com` |
| **App Directory (Staging)** | `/var/www/vhosts/tampabusinesswebsites.com/stpetebjj.tampabusinesswebsites.com` |
| **Plesk System User** | `tampabusinesswebsites` (`psacln` / `psaserv`) |
| **Python Runtime** | `/usr/bin/python3.12` (venv at `<app_dir>/venv`) |
| **Systemd Service** | `stpetebjj-web.service` |
| **Internal Bind** | `127.0.0.1:8196` (localhost-only, proxied by Plesk nginx) |
| **Nginx Custom Directives** | `/var/www/vhosts/system/stpetebjj.tampabusinesswebsites.com/conf/vhost_nginx.conf` |

### Quick SSH Commands
```bash
# Interactive shell
ssh hostinger-vps

# Direct SSH without config alias
ssh -i C:/Users/antho/.ssh/llc_hostinger root@93.127.216.24

# Check service status & logs
ssh hostinger-vps "systemctl status stpetebjj-web --no-pager"
ssh hostinger-vps "journalctl -u stpetebjj-web -n 60 --no-pager"

# Restart app
ssh hostinger-vps "systemctl restart stpetebjj-web"
```

---

## 2. How the App Runs on Plesk

- **FastAPI + Uvicorn** runs natively in a Python 3.12 virtual environment (`venv/bin/uvicorn`) managed by `systemd` (`/etc/systemd/system/stpetebjj-web.service`), bound strictly to `127.0.0.1:8196`.
- **Plesk Nginx** handles HTTPS/TLS (Let's Encrypt) and proxies traffic to `http://127.0.0.1:8196` via `/var/www/vhosts/system/stpetebjj.tampabusinesswebsites.com/conf/vhost_nginx.conf`.
- **Static & Uploaded Media** (`/static/` and `/wp-content/uploads/`) are served directly by FastAPI (and can also be cached by nginx).
- **Persistent Server State** (NEVER overwrite on code deploys):
  - `data/stpetebjj.db` — SQLite database holding CMS edits, admin settings, reCAPTCHA/AI keys, SMTP settings, and CRM leads.
  - `static/uploads/admin/` — Admin drag-and-drop uploaded images/PDFs.
  - `backups/` — On-demand ZIP backups created from the Admin Console.
  - `.env` — Environment variables (`BASE_URL`, `SECRET_KEY`, `STAGING_NOINDEX`, etc.), `chmod 600`.

---

## 3. Deploying Updates from Windows

### Option A: Sync code over SSH (recommended — preserves server DB & uploads)
From PowerShell on Windows (repo root `H:\site_conversions\stpetebjj-python`). Always archive to a temp file + `scp` (Windows PowerShell 5.1 corrupts raw binary pipes):

```powershell
$tar = "$env:TEMP\stpetebjj-update.tar.gz"
tar --exclude=".git" --exclude=".env" --exclude="venv" --exclude=".venv" --exclude="__pycache__" --exclude="backups/*" --exclude="data/stpetebjj.db*" --exclude="static/uploads/admin/*" -czf $tar .
scp $tar hostinger-vps:/tmp/stpetebjj-update.tar.gz
Remove-Item $tar -Force
ssh hostinger-vps "tar -xzf /tmp/stpetebjj-update.tar.gz --no-same-owner -C /var/www/vhosts/tampabusinesswebsites.com/stpetebjj.tampabusinesswebsites.com && rm -f /tmp/stpetebjj-update.tar.gz && bash /var/www/vhosts/tampabusinesswebsites.com/stpetebjj.tampabusinesswebsites.com/scripts/deploy.sh"
```

### Option B: Run `scripts/deploy.sh` directly on the VPS
```bash
ssh hostinger-vps "bash /var/www/vhosts/tampabusinesswebsites.com/stpetebjj.tampabusinesswebsites.com/scripts/deploy.sh"
```

`scripts/deploy.sh`:
1. Backs up `data/stpetebjj.db` into `backups/` before touching anything.
2. Installs/updates Python dependencies into `venv/` from `requirements.txt`.
3. Restores ownership (`tampabusinesswebsites:psacln`) on writable directories (`data/`, `backups/`, `static/uploads/`).
4. Restarts `stpetebjj-web.service` and checks health on `http://127.0.0.1:8196/`.

---

## 4. Environment File (`.env`)

On **staging** (`stpetebjj.tampabusinesswebsites.com`):
```env
DOMAIN=stpetebjj.tampabusinesswebsites.com
BASE_URL=https://stpetebjj.tampabusinesswebsites.com
STAGING_NOINDEX=true
SECRET_KEY=<generated-random-secret>
ADMIN_PATH=/admin-25263863535
SMTP_HOST=localhost
SMTP_PORT=25
SMTP_FROM=noreply@stpetebjj.com
```

> `STAGING_NOINDEX=true` serves `Disallow: /` in `/robots.txt` and sends `X-Robots-Tag: noindex, nofollow` on every response so search engines will not index the staging preview before cutover.

---

## 5. Cutting Over to `www.stpetebjj.com` (When Owner Approves)

1. Create `stpetebjj.com` in Plesk (with **Preferred domain: `www.stpetebjj.com`**) and issue a Let's Encrypt certificate covering both `stpetebjj.com` and `www.stpetebjj.com`.
2. Move/copy the app directory (including `data/stpetebjj.db`, `static/uploads/admin/`, and `.env`) to `/var/www/vhosts/stpetebjj.com/httpdocs` (or point `stpetebjj.com`'s `vhost_nginx.conf` to `http://127.0.0.1:8196` and update `stpetebjj-web.service` paths if moving).
3. Update `.env`:
   - `DOMAIN=www.stpetebjj.com`
   - `BASE_URL=https://www.stpetebjj.com`
   - `STAGING_NOINDEX=false`
4. Restart `stpetebjj-web.service`:
   ```bash
   ssh hostinger-vps "systemctl restart stpetebjj-web"
   ```
5. In the Admin Console (`/admin-25263863535`):
   - Configure Plesk SMTP (`localhost:25` or `mail.stpetebjj.com:587`) and send a Branded Test Email.
   - Verify Google reCAPTCHA v3 keys (making sure `stpetebjj.com` and `www.stpetebjj.com` are allowed in Google reCAPTCHA admin).
   - Enable Geo-IP / WAF settings as desired.
6. Point DNS `A` records for `@` and `www` on `stpetebjj.com` to `93.127.216.24`.
7. Verify `https://www.stpetebjj.com/robots.txt`, `https://www.stpetebjj.com/sitemap.xml`, and `https://stpetebjj.com` → 301 redirect to `https://www.stpetebjj.com`.
