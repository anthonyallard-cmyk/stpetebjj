# St. Pete Brazilian Jiu-Jitsu — Project & Deployment Instructions

## Stack & Local Dev
- **Stack:** Python 3.12 + FastAPI + Uvicorn + Jinja2 + SQLite (`data/stpetebjj.db`) + Tailwind CSS.
- **Local Docker:** `docker compose up -d` (container `spb-py-web`, bound to `127.0.0.1:48828`, never exposed on `0.0.0.0`).
- **Admin Console:** `/admin-25263863535` (CMS for instructors, blog, pages, galleries, memberships, social links, AI chat agent, CRM inquiries, Plesk SMTP, reCAPTCHA keys, security & backups).
- **AI Chat Policy:** Default Gemini model is `gemini-3.5-flash-lite` (never downgrade to Gemini 1.x/2.x). API keys and reCAPTCHA keys live in SQLite `site_settings` (never hardcode secrets in git).

## Plesk VPS SSH & Deployment (Hostinger KVM8)
- **Server IP:** `93.127.216.24` (`srv1172988.hstgr.cloud` — AlmaLinux 9 + Plesk Obsidian)
- **SSH Alias:** `ssh hostinger-vps` (also aliased in `~/.ssh/config` as `tbw-prod`, `tampabusinesswebsites-prod`, `llc-hostinger`)
- **SSH Command (direct):** `ssh -i C:/Users/antho/.ssh/llc_hostinger root@93.127.216.24`
- **Staging Domain:** `https://stpetebjj.tampabusinesswebsites.com`
- **Production Domain (after cutover):** `https://www.stpetebjj.com`
- **VPS App Path:** `/var/www/vhosts/tampabusinesswebsites.com/stpetebjj.tampabusinesswebsites.com`
- **Systemd Unit:** `stpetebjj-web.service` (Python 3.12 venv + Uvicorn on `127.0.0.1:8196`, proxied by Plesk nginx via `/var/www/vhosts/system/stpetebjj.tampabusinesswebsites.com/conf/vhost_nginx.conf`)
- **VPS Env File:** `/var/www/vhosts/tampabusinesswebsites.com/stpetebjj.tampabusinesswebsites.com/.env` (server-owned, `chmod 600`, never committed)

See [docs/deployment.md](docs/deployment.md) for full SSH setup, deploy commands (`./scripts/deploy.sh`), backup/data preservation rules, and the cutover checklist to `stpetebjj.com`.
