import hashlib
import hmac
import json
import re
import secrets
import time
from collections import defaultdict, deque
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import quote_plus
from fastapi import APIRouter, Request, Form, UploadFile, File
from fastapi.responses import HTMLResponse, RedirectResponse, FileResponse, JSONResponse
from fastapi.templating import Jinja2Templates
from app.config import settings, TEMPLATES_DIR, BACKUPS_DIR, UPLOADS_DIR, DB_PATH
from app.database import db_cursor, get_site_settings, update_site_setting, get_social_links
from app.middleware import get_client_ip
from app.services.geo_security import ban_ip, unban_ip, list_banned_ips, is_ip_in_list, lookup_country
from app.services.backup_service import create_backup_archive, list_backups
from app.services.ai_chat import fetch_compatible_models, PROVIDER_LABELS, PROVIDER_MODELS_CATALOG
from app.services.email_service import (
    CRM_STATUS_OPTIONS,
    CRM_STATUS_LABELS,
    EMAIL_SCENARIO_CATALOG,
    dispatch_email,
    render_scenario_preview,
    send_admin_password_changed_email,
    send_admin_password_reset_email,
    send_admin_security_alert_email,
    send_contact_status_email,
    send_quote_notification,
    send_smtp_test_email,
)

router = APIRouter()
templates = Jinja2Templates(directory=str(TEMPLATES_DIR))
ADMIN_BASE = settings.ADMIN_PATH

PBKDF2_ITERATIONS = 260_000
MAX_UPLOAD_BYTES = 15 * 1024 * 1024
EMAIL_PREVIEW_CSP = "sandbox; default-src 'none'; style-src 'unsafe-inline'; img-src 'self' data: https:;"

_LOGIN_FAIL_BUCKETS: dict[str, deque[float]] = defaultdict(deque)
_FORGOT_PW_BUCKETS: dict[str, deque[float]] = defaultdict(deque)
_LAST_SECURITY_ALERT_TS: float = 0.0


def _check_bucket_limit(buckets: dict[str, deque[float]], ip: str, limit: int, window_sec: int) -> bool:
    now = time.time()
    if len(buckets) > 2048 and ip not in buckets:
        stale = [k for k, q in list(buckets.items()) if not q or (now - q[-1]) > window_sec]
        for k in stale[:512]:
            buckets.pop(k, None)
    dq = buckets[ip]
    while dq and (now - dq[0]) > window_sec:
        dq.popleft()
    return len(dq) < limit


def is_authenticated(request: Request) -> bool:
    return request.session.get("admin_authenticated") is True


def verify_password(plain_pw: str, stored_hash: str) -> bool:
    if not stored_hash or ":" not in stored_hash:
        return False
    if stored_hash.startswith("pbkdf2_sha256:"):
        parts = stored_hash.split(":")
        if len(parts) != 4:
            return False
        _, iter_str, salt, expected = parts
        try:
            iters = int(iter_str)
        except ValueError:
            return False
        dk = hashlib.pbkdf2_hmac("sha256", plain_pw.encode("utf-8"), salt.encode("utf-8"), iters).hex()
        return hmac.compare_digest(dk, expected)
    salt, h = stored_hash.split(":", 1)
    calc = hashlib.sha256((salt + plain_pw).encode("utf-8")).hexdigest()
    return hmac.compare_digest(calc, h)


def hash_password(plain_pw: str) -> str:
    salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", plain_pw.encode("utf-8"), salt.encode("utf-8"), PBKDF2_ITERATIONS).hex()
    return f"pbkdf2_sha256:{PBKDF2_ITERATIONS}:{salt}:{dk}"


def _is_reset_token_expired(expires_str: str | None) -> bool:
    if not expires_str or not str(expires_str).strip():
        return True
    try:
        exp_dt = datetime.strptime(str(expires_str).strip(), "%Y-%m-%d %H:%M:%S")
        return datetime.now() > exp_dt
    except Exception:
        return True


def _validate_uploaded_file_bytes(ext: str, content: bytes) -> tuple[bool, str]:
    if not content:
        return False, "Uploaded file is empty."
    head = content[:4096].lower()
    if ext != ".pdf" and any(sig in head for sig in (b"<script", b"<?php", b"<svg", b"<!doctype html", b"<html")):
        return False, "Invalid image content detected."
    if ext in (".jpg", ".jpeg") and not content.startswith(b"\xff\xd8\xff"):
        return False, "File is not a valid JPEG image."
    if ext == ".png" and not content.startswith(b"\x89PNG\r\n\x1a\n"):
        return False, "File is not a valid PNG image."
    if ext == ".gif" and not (content.startswith(b"GIF87a") or content.startswith(b"GIF89a")):
        return False, "File is not a valid GIF image."
    if ext == ".webp" and not (len(content) >= 12 and content[:4] == b"RIFF" and content[8:12] == b"WEBP"):
        return False, "File is not a valid WebP image."
    if ext == ".ico" and not content.startswith(b"\x00\x00\x01\x00"):
        return False, "File is not a valid ICO file."
    if ext == ".pdf" and not content.startswith(b"%PDF-"):
        return False, "File is not a valid PDF document."
    return True, ""


def slugify(text: str) -> str:
    s = re.sub(r"[^a-zA-Z0-9\s-]", "", text.lower()).strip()
    s = re.sub(r"[\s_-]+", "-", s)
    return s or f"item-{int(time.time())}"


@router.get(f"{ADMIN_BASE}/login", response_class=HTMLResponse)
async def admin_login_page(request: Request, error: str = "", msg: str = ""):
    if is_authenticated(request):
        return RedirectResponse(url=ADMIN_BASE, status_code=302)
    return templates.TemplateResponse(
        request,
        "admin/login.html",
        {"admin_path": ADMIN_BASE, "error": error, "msg": msg, "mode": "login", "site": get_site_settings()},
    )


LOGIN_MAX_ATTEMPTS = 5
LOGIN_WINDOW_SECONDS = 900


@router.post(f"{ADMIN_BASE}/login")
async def admin_login_submit(
    request: Request,
    username: str = Form(...),
    password: str = Form(...),
):
    global _LAST_SECURITY_ALERT_TS
    ip_addr = get_client_ip(request)
    site = get_site_settings()
    if not _check_bucket_limit(_LOGIN_FAIL_BUCKETS, ip_addr, limit=LOGIN_MAX_ATTEMPTS, window_sec=LOGIN_WINDOW_SECONDS):
        return templates.TemplateResponse(
            request,
            "admin/login.html",
            {
                "admin_path": ADMIN_BASE,
                "error": "Your IP has been blocked due to too many failed login attempts.",
                "msg": "",
                "mode": "login",
                "site": site,
            },
            status_code=403,
        )

    ident = username.strip()
    country = lookup_country(ip_addr)
    ua = request.headers.get("user-agent", "")[:200]
    auth_ok = False
    auth_username = ""

    with db_cursor() as cur:
        cur.execute(
            """
            SELECT id, username, password_hash, failed_attempts
            FROM users
            WHERE (LOWER(username) = LOWER(?) OR LOWER(email) = LOWER(?))
              AND is_active = 1
            ORDER BY CASE WHEN LOWER(username) = LOWER(?) THEN 0 ELSE 1 END
            LIMIT 1
            """,
            (ident, ident, ident),
        )
        user = cur.fetchone()
        if user and verify_password(password, user["password_hash"]):
            new_pw_hash = user["password_hash"]
            if not str(new_pw_hash).startswith("pbkdf2_sha256:"):
                new_pw_hash = hash_password(password)
            cur.execute(
                "UPDATE users SET password_hash = ?, failed_attempts = 0, last_login_at = ? WHERE id = ?",
                (new_pw_hash, datetime.now().strftime("%Y-%m-%d %H:%M:%S"), user["id"]),
            )
            auth_ok = True
            auth_username = user["username"]
        else:
            _LOGIN_FAIL_BUCKETS[ip_addr].append(time.time())
            ip_fails = len(_LOGIN_FAIL_BUCKETS[ip_addr])
            if user:
                user_fails = int(user["failed_attempts"] or 0) + 1
                cur.execute("UPDATE users SET failed_attempts = ? WHERE id = ?", (user_fails, user["id"]))
            try:
                cur.execute(
                    "INSERT INTO security_events (ip_address, country_code, request_path, reason, user_agent) VALUES (?, ?, ?, ?, ?)",
                    (ip_addr, country, f"{ADMIN_BASE}/login", f"Failed Admin Login Attempt #{ip_fails}/{LOGIN_MAX_ATTEMPTS} for '{ident[:64]}'", ua),
                )
            except Exception:
                pass

    if auth_ok:
        _LOGIN_FAIL_BUCKETS.pop(ip_addr, None)
        request.session.clear()
        request.session["admin_authenticated"] = True
        request.session["admin_user"] = auth_username
        return RedirectResponse(url=ADMIN_BASE, status_code=302)

    if ip_fails >= LOGIN_MAX_ATTEMPTS:
        whitelist = site.get("geo_ip_whitelist", "")
        banned_ok = False
        if not is_ip_in_list(ip_addr, whitelist):
            banned_ok = ban_ip(
                ip_addr,
                reason=f"Auto-banned after {ip_fails} failed admin login attempts",
                failed_attempts=ip_fails,
                banned_by="auto",
            )
        try:
            with db_cursor() as cur:
                cur.execute(
                    "INSERT INTO security_events (ip_address, country_code, request_path, reason, user_agent) VALUES (?, ?, ?, ?, ?)",
                    (ip_addr, country, f"{ADMIN_BASE}/login", f"IP Auto-Banned ({ip_fails} failed login attempts)", ua),
                )
        except Exception:
            pass
        now_ts = time.time()
        if (now_ts - _LAST_SECURITY_ALERT_TS) > 900:
            _LAST_SECURITY_ALERT_TS = now_ts
            send_admin_security_alert_email(
                event_title=f"IP Auto-Banned After {ip_fails} Failed Admin Logins",
                ip_address=ip_addr,
                details=f"{ip_fails} failed login attempts for '{ident[:64]}'. Persistent IP ban applied: {banned_ok}.",
            )
        return templates.TemplateResponse(
            request,
            "admin/login.html",
            {
                "admin_path": ADMIN_BASE,
                "error": "Your IP has been automatically banned after 5 failed login attempts.",
                "msg": "",
                "mode": "login",
                "site": site,
            },
            status_code=403,
        )

    remaining = max(0, LOGIN_MAX_ATTEMPTS - ip_fails)
    return templates.TemplateResponse(
        request,
        "admin/login.html",
        {
            "admin_path": ADMIN_BASE,
            "error": f"Invalid username or password. ({remaining} {'attempt' if remaining == 1 else 'attempts'} remaining before automatic IP ban.)",
            "msg": "",
            "mode": "login",
            "site": site,
        },
        status_code=401,
    )


@router.get(f"{ADMIN_BASE}/forgot-password", response_class=HTMLResponse)
async def admin_forgot_password_page(request: Request, error: str = "", msg: str = ""):
    return templates.TemplateResponse(
        request,
        "admin/login.html",
        {"admin_path": ADMIN_BASE, "error": error, "msg": msg, "mode": "forgot", "site": get_site_settings()},
    )


@router.post(f"{ADMIN_BASE}/forgot-password", response_class=HTMLResponse)
async def admin_forgot_password_submit(request: Request, identifier: str = Form(...)):
    ident = identifier.strip()
    ip_addr = get_client_ip(request)
    site = get_site_settings()
    if not _check_bucket_limit(_FORGOT_PW_BUCKETS, ip_addr, limit=3, window_sec=900):
        return templates.TemplateResponse(
            request,
            "admin/login.html",
            {
                "admin_path": ADMIN_BASE,
                "error": "Too many reset requests. Please wait 15 minutes before trying again.",
                "msg": "",
                "mode": "forgot",
                "site": site,
            },
            status_code=429,
        )
    _FORGOT_PW_BUCKETS[ip_addr].append(time.time())
    base_url = settings.BASE_URL.rstrip("/")

    with db_cursor() as cur:
        cur.execute(
            "SELECT id, username, email FROM users WHERE (LOWER(username) = LOWER(?) OR LOWER(email) = LOWER(?)) AND is_active = 1",
            (ident, ident),
        )
        user = cur.fetchone()
        if user:
            token = f"spbjj-{secrets.token_urlsafe(24)}"
            expires_at = (datetime.now() + timedelta(minutes=60)).strftime("%Y-%m-%d %H:%M:%S")
            cur.execute(
                "UPDATE users SET reset_token = ?, reset_expires_at = ? WHERE id = ?",
                (token, expires_at, user["id"]),
            )
            recipient = (user["email"] or site.get("email_contact") or "info@stpetebjj.com").strip()
            reset_url = f"{base_url}{ADMIN_BASE}/reset-password?token={token}"
            send_admin_password_reset_email(
                username=user["username"],
                recipient_email=recipient,
                reset_url=reset_url,
                ip_address=ip_addr,
            )

    return templates.TemplateResponse(
        request,
        "admin/login.html",
        {
            "admin_path": ADMIN_BASE,
            "error": "",
            "msg": "If that account exists, a branded password reset link has been sent to the administrator email on file.",
            "mode": "forgot",
            "site": site,
        },
    )


@router.get(f"{ADMIN_BASE}/reset-password", response_class=HTMLResponse)
async def admin_reset_password_page(request: Request, token: str = "", error: str = ""):
    site = get_site_settings()
    if not token.strip():
        return RedirectResponse(url=f"{ADMIN_BASE}/forgot-password?error=Invalid+or+missing+reset+token", status_code=302)

    with db_cursor() as cur:
        cur.execute("SELECT id, username, reset_expires_at FROM users WHERE reset_token = ? AND is_active = 1", (token.strip(),))
        user = cur.fetchone()
        if not user or _is_reset_token_expired(user["reset_expires_at"]):
            if user:
                cur.execute("UPDATE users SET reset_token = '', reset_expires_at = '' WHERE id = ?", (user["id"],))
            return templates.TemplateResponse(
                request,
                "admin/login.html",
                {
                    "admin_path": ADMIN_BASE,
                    "error": "This password reset link is invalid, expired, or has already been used.",
                    "msg": "",
                    "mode": "forgot",
                    "site": site,
                },
            )

    return templates.TemplateResponse(
        request,
        "admin/login.html",
        {
            "admin_path": ADMIN_BASE,
            "error": error,
            "msg": "",
            "mode": "reset",
            "token": token.strip(),
            "site": site,
        },
    )


@router.post(f"{ADMIN_BASE}/reset-password", response_class=HTMLResponse)
async def admin_reset_password_submit(
    request: Request,
    token: str = Form(...),
    new_password: str = Form(...),
    confirm_password: str = Form(...),
):
    site = get_site_settings()
    ip_addr = get_client_ip(request)
    if len(new_password.strip()) < 8 or new_password != confirm_password:
        return templates.TemplateResponse(
            request,
            "admin/login.html",
            {
                "admin_path": ADMIN_BASE,
                "error": "Passwords must match and be at least 8 characters long.",
                "msg": "",
                "mode": "reset",
                "token": token.strip(),
                "site": site,
            },
        )

    with db_cursor() as cur:
        cur.execute("SELECT id, username, email, reset_expires_at FROM users WHERE reset_token = ? AND is_active = 1", (token.strip(),))
        user = cur.fetchone()
        if not user or _is_reset_token_expired(user["reset_expires_at"]):
            if user:
                cur.execute("UPDATE users SET reset_token = '', reset_expires_at = '' WHERE id = ?", (user["id"],))
            return RedirectResponse(url=f"{ADMIN_BASE}/forgot-password?error=Reset+token+expired+or+invalid", status_code=302)

        new_hash = hash_password(new_password.strip())
        cur.execute(
            "UPDATE users SET password_hash = ?, reset_token = '', reset_expires_at = '', failed_attempts = 0 WHERE id = ?",
            (new_hash, user["id"]),
        )
        recipient = (user["email"] or site.get("email_contact") or "info@stpetebjj.com").strip()
        send_admin_password_changed_email(username=user["username"], recipient_email=recipient, ip_address=ip_addr)

    return RedirectResponse(url=f"{ADMIN_BASE}/login?msg=Password+Successfully+Reset!+Please+Sign+In.", status_code=302)


@router.get(f"{ADMIN_BASE}/logout")
async def admin_logout(request: Request):
    request.session.clear()
    return RedirectResponse(url=f"{ADMIN_BASE}/login", status_code=302)


# =====================================================================
# DRAG-AND-DROP IMAGE & FILE UPLOAD API
# =====================================================================
@router.post(f"{ADMIN_BASE}/upload")
async def admin_upload_file(request: Request, file: UploadFile = File(...)):
    if not is_authenticated(request):
        return JSONResponse({"ok": False, "error": "Unauthorized"}, status_code=401)

    orig_name = file.filename or "upload.jpg"
    ext = Path(orig_name).suffix.lower()
    allowed_exts = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".pdf", ".ico"}
    if ext not in allowed_exts:
        return JSONResponse({"ok": False, "error": f"Unsupported file type: {ext}"}, status_code=400)

    content = await file.read(MAX_UPLOAD_BYTES + 1)
    if len(content) > MAX_UPLOAD_BYTES:
        return JSONResponse({"ok": False, "error": "File exceeds 15 MB limit."}, status_code=413)

    valid_bytes, byte_err = _validate_uploaded_file_bytes(ext, content)
    if not valid_bytes:
        return JSONResponse({"ok": False, "error": byte_err}, status_code=400)

    stem = slugify(Path(orig_name).stem)[:48]
    timestamp = int(time.time() * 1000)
    safe_filename = f"{stem}-{timestamp}{ext}"

    admin_upload_dir = UPLOADS_DIR / "admin"
    admin_upload_dir.mkdir(parents=True, exist_ok=True)
    dest_path = admin_upload_dir / safe_filename
    dest_path.write_bytes(content)

    public_url = f"/wp-content/uploads/admin/{safe_filename}"
    return JSONResponse({
        "ok": True,
        "url": public_url,
        "filename": safe_filename,
        "size_kb": round(len(content) / 1024, 1),
    })


# =====================================================================
# MAIN ADMIN DASHBOARD
# =====================================================================
@router.get(ADMIN_BASE, response_class=HTMLResponse)
async def admin_dashboard(request: Request, tab: str = "overview", msg: str = "", status_filter: str = "all"):
    if not is_authenticated(request):
        return RedirectResponse(url=f"{ADMIN_BASE}/login", status_code=302)

    site = dict(get_site_settings())
    for secret_k in (
        "recaptcha_secret_key",
        "stripe_secret_key",
        "smtp_pass",
        "ai_gemini_key",
        "ai_openai_key",
        "ai_anthropic_key",
        "ai_xai_key",
        "ai_deepseek_key",
        "ai_openrouter_key",
    ):
        if site.get(secret_k):
            site[secret_k] = "••••••••••••"
    try:
        extra_socials = json.loads(site.get("extra_socials_json") or "[]")
        if not isinstance(extra_socials, list):
            extra_socials = []
    except Exception:
        extra_socials = []

    with db_cursor() as cur:
        if status_filter and status_filter != "all":
            cur.execute("SELECT * FROM quotes WHERE status = ? ORDER BY created_at DESC LIMIT 150", (status_filter,))
        else:
            cur.execute("SELECT * FROM quotes ORDER BY created_at DESC LIMIT 150")
        quotes = [dict(r) for r in cur.fetchall()]

        cur.execute("SELECT status, COUNT(*) AS cnt FROM quotes GROUP BY status")
        raw_counts = {r["status"]: r["cnt"] for r in cur.fetchall()}
        crm_status_counts = {code: raw_counts.get(code, 0) for code, _, _ in CRM_STATUS_OPTIONS}
        crm_status_counts["all"] = sum(raw_counts.values())

        cur.execute("SELECT * FROM email_logs ORDER BY id DESC LIMIT 40")
        email_logs = [dict(r) for r in cur.fetchall()]

        cur.execute("SELECT * FROM programs ORDER BY sort_order ASC, id ASC")
        programs = [dict(r) for r in cur.fetchall()]

        cur.execute("SELECT * FROM memberships ORDER BY sort_order ASC, id ASC")
        memberships = [dict(r) for r in cur.fetchall()]

        cur.execute("SELECT * FROM instructors ORDER BY featured DESC, sort_order ASC, id ASC")
        instructors = [dict(r) for r in cur.fetchall()]

        cur.execute("SELECT * FROM galleries ORDER BY sort_order ASC, id ASC")
        galleries = [dict(r) for r in cur.fetchall()]
        for g in galleries:
            cur.execute("SELECT * FROM gallery_photos WHERE gallery_id = ? ORDER BY sort_order ASC, id ASC", (g["id"],))
            g["photos"] = [dict(p) for p in cur.fetchall()]

        cur.execute("SELECT * FROM posts ORDER BY published_at DESC, id DESC")
        posts = [dict(r) for r in cur.fetchall()]

        cur.execute("SELECT * FROM pages ORDER BY id ASC")
        pages = [dict(r) for r in cur.fetchall()]

        cur.execute("SELECT * FROM lineage_entries ORDER BY sort_order ASC, id ASC")
        lineage_entries = [dict(r) for r in cur.fetchall()]

        cur.execute("SELECT * FROM faqs ORDER BY sort_order ASC, id ASC")
        faqs = [dict(r) for r in cur.fetchall()]

        cur.execute("SELECT * FROM security_events ORDER BY created_at DESC LIMIT 60")
        security_events = [dict(r) for r in cur.fetchall()]

        banned_ips = list_banned_ips()

        cur.execute("SELECT COUNT(*) AS c FROM quotes WHERE status = 'new'")
        new_quotes_count = cur.fetchone()["c"]

        cur.execute("SELECT * FROM ai_chat_sessions ORDER BY updated_at DESC LIMIT 30")
        ai_sessions = [dict(r) for r in cur.fetchall()]
        for s in ai_sessions:
            cur.execute("SELECT role, content, flagged, created_at FROM ai_chat_messages WHERE session_id = ? ORDER BY id ASC", (s["session_id"],))
            s["messages"] = [dict(m) for m in cur.fetchall()]

        cur.execute(
            "SELECT id, username, email, display_name, role, is_active, failed_attempts, last_login_at, created_at "
            "FROM users ORDER BY is_active DESC, id ASC"
        )
        admin_users = [dict(r) for r in cur.fetchall()]

        cur.execute("SELECT * FROM legacy_redirects ORDER BY hit_count DESC, id ASC")
        legacy_redirects = [dict(r) for r in cur.fetchall()]

    # List recent uploaded files in /wp-content/uploads/admin
    admin_upload_dir = UPLOADS_DIR / "admin"
    admin_upload_dir.mkdir(parents=True, exist_ok=True)
    uploaded_files = []
    for p in sorted(admin_upload_dir.iterdir(), key=lambda x: x.stat().st_mtime, reverse=True)[:100]:
        if p.is_file():
            ext = p.suffix.lower()
            uploaded_files.append({
                "filename": p.name,
                "url": f"/wp-content/uploads/admin/{p.name}",
                "size_kb": round(p.stat().st_size / 1024, 1),
                "is_image": ext in {".jpg", ".jpeg", ".png", ".webp", ".gif", ".svg", ".ico"},
                "modified": datetime.fromtimestamp(p.stat().st_mtime).strftime("%Y-%m-%d %H:%M"),
            })

    backups = list_backups()
    current_ai_provider = (site.get("ai_provider") or "gemini").strip().lower()
    ai_initial_models = PROVIDER_MODELS_CATALOG.get(current_ai_provider, PROVIDER_MODELS_CATALOG["gemini"])
    current_admin_user = request.session.get("admin_user") or "admin"
    db_size_kb = round(DB_PATH.stat().st_size / 1024, 1) if DB_PATH.exists() else 0

    return templates.TemplateResponse(
        request,
        "admin/dashboard.html",
        {
            "admin_path": ADMIN_BASE,
            "active_tab": tab,
            "msg": msg,
            "status_filter": status_filter,
            "crm_statuses": CRM_STATUS_OPTIONS,
            "crm_status_labels": CRM_STATUS_LABELS,
            "crm_status_counts": crm_status_counts,
            "email_logs": email_logs,
            "site": site,
            "extra_socials": extra_socials,
            "social_links": get_social_links(site),
            "quotes": quotes,
            "new_quotes_count": new_quotes_count,
            "programs": programs,
            "memberships": memberships,
            "instructors": instructors,
            "galleries": galleries,
            "posts": posts,
            "pages": pages,
            "lineage_entries": lineage_entries,
            "faqs": faqs,
            "uploaded_files": uploaded_files,
            "security_events": security_events,
            "banned_ips": banned_ips,
            "backups": backups,
            "ai_sessions": ai_sessions,
            "ai_providers": PROVIDER_LABELS,
            "ai_models_catalog": PROVIDER_MODELS_CATALOG,
            "ai_initial_models": ai_initial_models,
            "email_scenarios": EMAIL_SCENARIO_CATALOG,
            "admin_users": admin_users,
            "legacy_redirects": legacy_redirects,
            "current_admin_user": current_admin_user,
            "db_size_kb": db_size_kb,
            "staging_noindex": settings.STAGING_NOINDEX,
            "base_url": settings.BASE_URL,
        },
    )


# =====================================================================
# INQUIRIES & CRM LEAD PIPELINE CRUD + BRANDED EMAILS
# =====================================================================
@router.post(f"{ADMIN_BASE}/quotes/status")
async def admin_update_quote(
    request: Request,
    quote_id: int = Form(...),
    status: str = Form(...),
    internal_notes: str = Form(""),
    assigned_to: str = Form(""),
    follow_up_date: str = Form(""),
    preferred_date: str = Form(""),
    send_status_email: str = Form("0"),
    custom_email_note: str = Form(""),
):
    if not is_authenticated(request):
        return RedirectResponse(url=f"{ADMIN_BASE}/login", status_code=302)

    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    quote_row = None
    with db_cursor() as cur:
        cur.execute(
            """
            UPDATE quotes
            SET status = ?, internal_notes = ?, assigned_to = ?, follow_up_date = ?,
                preferred_date = COALESCE(NULLIF(?, ''), preferred_date),
                updated_at = ?
            WHERE id = ?
            """,
            (
                status.strip(),
                internal_notes.strip(),
                assigned_to.strip(),
                follow_up_date.strip(),
                preferred_date.strip(),
                now_str,
                quote_id,
            ),
        )
        cur.execute("SELECT * FROM quotes WHERE id = ?", (quote_id,))
        row = cur.fetchone()
        if row:
            quote_row = dict(row)

    status_label = CRM_STATUS_LABELS.get(status, status)
    msg_text = f"Contact+Updated+to+{status_label.replace(' ', '+')}"

    if send_status_email == "1" and quote_row:
        sent_ok, _ = send_contact_status_email(
            quote_row=quote_row,
            new_status=status.strip(),
            custom_note=custom_email_note.strip(),
        )
        if sent_ok:
            msg_text += "+%26+Branded+Email+Sent+via+SMTP"
        else:
            msg_text += "+%26+Branded+Email+Logged+to+Outbox"

    return RedirectResponse(url=f"{ADMIN_BASE}?tab=inquiries&msg={msg_text}", status_code=302)


@router.post(f"{ADMIN_BASE}/quotes/add")
async def admin_add_quote(
    request: Request,
    name: str = Form(...),
    email: str = Form(...),
    phone: str = Form(""),
    program_interest: str = Form("Free Introductory Class (Fundamentals)"),
    experience_level: str = Form("Brand New Beginner"),
    preferred_date: str = Form(""),
    status: str = Form("new"),
    assigned_to: str = Form("Professor Sean"),
    internal_notes: str = Form(""),
    send_welcome: str = Form("1"),
):
    if not is_authenticated(request):
        return RedirectResponse(url=f"{ADMIN_BASE}/login", status_code=302)

    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with db_cursor() as cur:
        cur.execute(
            """
            INSERT INTO quotes (
                name, email, phone, program_interest, experience_level,
                preferred_date, status, assigned_to, internal_notes,
                source_page, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'Admin Walk-In / Phone', ?)
            """,
            (
                name.strip(),
                email.strip(),
                phone.strip(),
                program_interest.strip(),
                experience_level.strip(),
                preferred_date.strip(),
                status.strip(),
                assigned_to.strip(),
                internal_notes.strip(),
                now_str,
            ),
        )
        quote_id = cur.lastrowid

    if send_welcome == "1":
        send_quote_notification(
            {
                "name": name.strip(),
                "email": email.strip(),
                "phone": phone.strip(),
                "program_interest": program_interest.strip(),
                "experience_level": experience_level.strip(),
                "preferred_date": preferred_date.strip(),
                "message": internal_notes.strip() or "Added via Admin CRM.",
                "source_page": "Admin CRM",
            },
            quote_id=quote_id or 0,
        )

    return RedirectResponse(url=f"{ADMIN_BASE}?tab=inquiries&msg=New+Contact+Added+to+CRM", status_code=302)


@router.post(f"{ADMIN_BASE}/smtp/save")
async def admin_save_smtp_settings(
    request: Request,
    smtp_host: str = Form("localhost"),
    smtp_port: str = Form("587"),
    smtp_encryption: str = Form("starttls"),
    smtp_user: str = Form(""),
    smtp_pass: str = Form(""),
    smtp_from_email: str = Form("info@stpetebjj.com"),
    smtp_from_name: str = Form("St. Pete Brazilian Jiu-Jitsu"),
    email_quotes: str = Form("info@stpetebjj.com, camaraogb@gmail.com, wmdanielwatson@gmail.com"),
    email_auto_reply_enabled: str = Form("true"),
):
    if not is_authenticated(request):
        return RedirectResponse(url=f"{ADMIN_BASE}/login", status_code=302)

    update_site_setting("smtp_host", smtp_host.strip() or "localhost")
    update_site_setting("smtp_port", smtp_port.strip() or "587")
    update_site_setting("smtp_encryption", smtp_encryption.strip().lower())
    update_site_setting("smtp_user", smtp_user.strip())
    if not smtp_pass.startswith("••••"):
        update_site_setting("smtp_pass", smtp_pass.strip())
    update_site_setting("smtp_from_email", smtp_from_email.strip() or "info@stpetebjj.com")
    update_site_setting("smtp_from_name", smtp_from_name.strip() or "St. Pete Brazilian Jiu-Jitsu")
    update_site_setting("email_quotes", email_quotes.strip())
    update_site_setting("email_auto_reply_enabled", "true" if email_auto_reply_enabled == "true" else "false")

    return RedirectResponse(url=f"{ADMIN_BASE}?tab=inquiries&msg=Plesk+SMTP+%26+Branded+Email+Settings+Saved", status_code=302)


@router.post(f"{ADMIN_BASE}/smtp/test")
async def admin_test_smtp(request: Request, test_recipient: str = Form(...)):
    if not is_authenticated(request):
        return RedirectResponse(url=f"{ADMIN_BASE}/login", status_code=302)
    sent_ok, detail = send_smtp_test_email(test_recipient.strip())
    if sent_ok:
        msg = f"Branded+Test+Email+Delivered+to+{test_recipient.strip()}"
    else:
        msg = f"Branded+Test+Email+Generated+%26+Saved+in+Outbox+Log+(SMTP:+{detail[:50].replace(' ', '+')})"
    return RedirectResponse(url=f"{ADMIN_BASE}?tab=inquiries&msg={msg}", status_code=302)


@router.get(f"{ADMIN_BASE}/emails/{{email_id}}/preview", response_class=HTMLResponse)
async def admin_preview_email(request: Request, email_id: int):
    if not is_authenticated(request):
        return RedirectResponse(url=f"{ADMIN_BASE}/login", status_code=302)
    with db_cursor() as cur:
        cur.execute("SELECT html_body FROM email_logs WHERE id = ?", (email_id,))
        row = cur.fetchone()
        if not row or not row["html_body"]:
            return HTMLResponse("<p>Email preview not found.</p>", status_code=404)
        body = row["html_body"].replace(f"{settings.BASE_URL.rstrip('/')}/static/", "/static/")
        return HTMLResponse(body, headers={"Content-Security-Policy": EMAIL_PREVIEW_CSP})


@router.get(f"{ADMIN_BASE}/emails/scenario/{{scenario_key}}", response_class=HTMLResponse)
async def admin_preview_scenario_email(request: Request, scenario_key: str):
    if not is_authenticated(request):
        return RedirectResponse(url=f"{ADMIN_BASE}/login", status_code=302)
    _, html_body = render_scenario_preview(scenario_key)
    body = html_body.replace(f"{settings.BASE_URL.rstrip('/')}/static/", "/static/")
    return HTMLResponse(body, headers={"Content-Security-Policy": EMAIL_PREVIEW_CSP})


@router.post(f"{ADMIN_BASE}/emails/scenario/{{scenario_key}}/send")
async def admin_send_scenario_sample(request: Request, scenario_key: str, recipient: str = Form(...)):
    if not is_authenticated(request):
        return RedirectResponse(url=f"{ADMIN_BASE}/login", status_code=302)
    subj, html_body = render_scenario_preview(scenario_key)
    sent_ok, _ = dispatch_email(
        recipients=[recipient.strip()],
        subject=f"[Preview] {subj}",
        html_body=html_body,
        template_type=f"preview_{scenario_key}",
        quote_id=0,
    )
    msg = f"Sample+({scenario_key})+Delivered+to+{recipient.strip()}" if sent_ok else f"Sample+({scenario_key})+Generated+%26+Logged+to+Outbox"
    return RedirectResponse(url=f"{ADMIN_BASE}?tab=inquiries&msg={msg}", status_code=302)


@router.post(f"{ADMIN_BASE}/account/password")
async def admin_change_password(
    request: Request,
    admin_email: str = Form("info@stpetebjj.com"),
    current_password: str = Form(...),
    new_password: str = Form(...),
    confirm_password: str = Form(...),
):
    if not is_authenticated(request):
        return RedirectResponse(url=f"{ADMIN_BASE}/login", status_code=302)
    if len(new_password.strip()) < 8 or new_password != confirm_password:
        return RedirectResponse(url=f"{ADMIN_BASE}?tab=security&msg=Error:+New+passwords+must+match+and+be+at+least+8+chars", status_code=302)

    username = request.session.get("admin_user") or "admin"
    ip_addr = get_client_ip(request)
    with db_cursor() as cur:
        cur.execute("SELECT id, username, password_hash FROM users WHERE username = ?", (username,))
        user = cur.fetchone()
        if not user or not verify_password(current_password, user["password_hash"]):
            return RedirectResponse(url=f"{ADMIN_BASE}?tab=security&msg=Error:+Current+password+is+incorrect", status_code=302)
        new_hash = hash_password(new_password.strip())
        cur.execute(
            "UPDATE users SET password_hash = ?, email = ?, failed_attempts = 0 WHERE id = ?",
            (new_hash, admin_email.strip(), user["id"]),
        )
    send_admin_password_changed_email(username=username, recipient_email=admin_email.strip(), ip_address=ip_addr)
    return RedirectResponse(url=f"{ADMIN_BASE}?tab=security&msg=Admin+Password+Updated+%26+Security+Confirmation+Email+Sent", status_code=302)


@router.post(f"{ADMIN_BASE}/quotes/delete")
async def admin_delete_quote(request: Request, quote_id: int = Form(...)):
    if not is_authenticated(request):
        return RedirectResponse(url=f"{ADMIN_BASE}/login", status_code=302)
    with db_cursor() as cur:
        cur.execute("DELETE FROM quotes WHERE id = ?", (quote_id,))
    return RedirectResponse(url=f"{ADMIN_BASE}?tab=inquiries&msg=Inquiry+Deleted", status_code=302)


# =====================================================================
# INSTRUCTORS CRUD (Add, Edit, Upload Photo, Rich Text Bio, Delete)
# =====================================================================
@router.post(f"{ADMIN_BASE}/instructors/save")
async def admin_save_instructor(
    request: Request,
    instructor_id: int = Form(0),
    name: str = Form(...),
    slug: str = Form(""),
    rank: str = Form("Black Belt"),
    role: str = Form("Instructor"),
    lineage: str = Form(""),
    image: str = Form("/static/images/logo-medallion.png"),
    bio: str = Form(""),
    sort_order: int = Form(10),
    featured: str = Form("0"),
):
    if not is_authenticated(request):
        return RedirectResponse(url=f"{ADMIN_BASE}/login", status_code=302)

    clean_slug = slug.strip() or slugify(name)
    is_featured = 1 if featured == "1" else 0
    clean_img = image.strip() or "/static/images/logo-medallion.png"

    with db_cursor() as cur:
        if instructor_id > 0:
            cur.execute(
                """
                UPDATE instructors
                SET name = ?, slug = ?, rank = ?, role = ?, lineage = ?, image = ?, bio = ?, sort_order = ?, featured = ?, status = 1
                WHERE id = ?
                """,
                (name.strip(), clean_slug, rank.strip(), role.strip(), lineage.strip(), clean_img, bio.strip(), sort_order, is_featured, instructor_id),
            )
            action_msg = f"Instructor+{name.strip().replace(' ', '+')}+Updated"
        else:
            cur.execute(
                """
                INSERT INTO instructors (name, slug, rank, role, lineage, bio, image, featured, sort_order, status)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1)
                """,
                (name.strip(), clean_slug, rank.strip(), role.strip(), lineage.strip(), bio.strip(), clean_img, is_featured, sort_order),
            )
            action_msg = f"New+Instructor+{name.strip().replace(' ', '+')}+Added"

    return RedirectResponse(url=f"{ADMIN_BASE}?tab=instructors&msg={action_msg}", status_code=302)


@router.post(f"{ADMIN_BASE}/instructors/delete")
async def admin_delete_instructor(request: Request, instructor_id: int = Form(...)):
    if not is_authenticated(request):
        return RedirectResponse(url=f"{ADMIN_BASE}/login", status_code=302)
    with db_cursor() as cur:
        cur.execute("DELETE FROM instructors WHERE id = ?", (instructor_id,))
    return RedirectResponse(url=f"{ADMIN_BASE}?tab=instructors&msg=Instructor+Removed", status_code=302)


# =====================================================================
# BLOG / MAT CORNER POSTS CRUD (Add, Edit, Upload Photo, Rich Text, Delete)
# =====================================================================
CATEGORY_LABELS = {
    "promotions": "Belt Promotions",
    "eventsgatherings": "Events & Gatherings",
    "seminars": "BJJ Seminars",
    "uncategorized": "Academy News",
}


@router.post(f"{ADMIN_BASE}/posts/save")
async def admin_save_post(
    request: Request,
    post_id: int = Form(0),
    title: str = Form(...),
    slug: str = Form(""),
    category_slug: str = Form("promotions"),
    published_at: str = Form(""),
    featured_image: str = Form(""),
    excerpt: str = Form(""),
    content: str = Form(""),
    status: str = Form("1"),
):
    if not is_authenticated(request):
        return RedirectResponse(url=f"{ADMIN_BASE}/login", status_code=302)

    clean_slug = slug.strip().strip("/") or slugify(title)
    cat_name = CATEGORY_LABELS.get(category_slug, "Academy News & Promotions")
    pub_date = published_at.strip() or datetime.now().strftime("%Y-%m-%d")
    is_active = 1 if status == "1" else 0
    feat_img = featured_image.strip() or "/wp-content/uploads/2019/02/BJJ_Promotions_2019-65.jpg"
    clean_excerpt = excerpt.strip()
    if not clean_excerpt and content:
        plain = re.sub(r"<[^>]+>", "", content).strip()
        clean_excerpt = plain[:180] + ("..." if len(plain) > 180 else "")

    with db_cursor() as cur:
        if post_id > 0:
            cur.execute(
                """
                UPDATE posts
                SET title = ?, slug = ?, category_slug = ?, category_name = ?, excerpt = ?, content = ?, featured_image = ?, published_at = ?, status = ?
                WHERE id = ?
                """,
                (title.strip(), clean_slug, category_slug, cat_name, clean_excerpt, content.strip(), feat_img, pub_date, is_active, post_id),
            )
            action_msg = "Blog+Post+Updated"
        else:
            cur.execute(
                """
                INSERT INTO posts (title, slug, category_slug, category_name, excerpt, content, featured_image, published_at, status)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (title.strip(), clean_slug, category_slug, cat_name, clean_excerpt, content.strip(), feat_img, pub_date, is_active),
            )
            action_msg = "New+Blog+Post+Published"

    return RedirectResponse(url=f"{ADMIN_BASE}?tab=posts&msg={action_msg}", status_code=302)


@router.post(f"{ADMIN_BASE}/posts/delete")
async def admin_delete_post(request: Request, post_id: int = Form(...)):
    if not is_authenticated(request):
        return RedirectResponse(url=f"{ADMIN_BASE}/login", status_code=302)
    with db_cursor() as cur:
        cur.execute("DELETE FROM posts WHERE id = ?", (post_id,))
    return RedirectResponse(url=f"{ADMIN_BASE}?tab=posts&msg=Blog+Post+Deleted", status_code=302)


# =====================================================================
# PAGES, HOMEPAGE AREAS, PROGRAMS, LINEAGE & FAQS CRUD
# =====================================================================
@router.post(f"{ADMIN_BASE}/homepage/save")
async def admin_save_homepage(
    request: Request,
    hero_kicker: str = Form(""),
    hero_headline_html: str = Form(""),
    hero_subtitle_html: str = Form(""),
    hero_slide_1: str = Form(""),
    hero_slide_2: str = Form(""),
    hero_slide_3: str = Form(""),
    hero_slide_4: str = Form(""),
    home_welcome_kicker: str = Form(""),
    home_welcome_heading_html: str = Form(""),
    home_welcome_body_html: str = Form(""),
    home_fundamentals_box_img: str = Form(""),
    home_advanced_box_img: str = Form(""),
    home_showcase_img_1: str = Form(""),
    home_showcase_img_2: str = Form(""),
):
    if not is_authenticated(request):
        return RedirectResponse(url=f"{ADMIN_BASE}/login", status_code=302)

    updates = {
        "hero_kicker": hero_kicker.strip(),
        "hero_headline_html": hero_headline_html.strip(),
        "hero_subtitle_html": hero_subtitle_html.strip(),
        "hero_slide_1": hero_slide_1.strip(),
        "hero_slide_2": hero_slide_2.strip(),
        "hero_slide_3": hero_slide_3.strip(),
        "hero_slide_4": hero_slide_4.strip(),
        "home_welcome_kicker": home_welcome_kicker.strip(),
        "home_welcome_heading_html": home_welcome_heading_html.strip(),
        "home_welcome_body_html": home_welcome_body_html.strip(),
        "home_fundamentals_box_img": home_fundamentals_box_img.strip(),
        "home_advanced_box_img": home_advanced_box_img.strip(),
        "home_showcase_img_1": home_showcase_img_1.strip(),
        "home_showcase_img_2": home_showcase_img_2.strip(),
    }
    for k, v in updates.items():
        if v:
            update_site_setting(k, v)

    return RedirectResponse(url=f"{ADMIN_BASE}?tab=pages&msg=Homepage+Text+and+Images+Updated", status_code=302)


@router.post(f"{ADMIN_BASE}/programs/save")
async def admin_save_program(
    request: Request,
    program_id: int = Form(0),
    name: str = Form(...),
    slug: str = Form(""),
    badge: str = Form("Core Curriculum"),
    level: str = Form("All Levels"),
    short_desc: str = Form(""),
    description: str = Form(""),
    image: str = Form("/static/images/program-fundamentals.jpg"),
    banner_image: str = Form(""),
    sort_order: int = Form(1),
):
    if not is_authenticated(request):
        return RedirectResponse(url=f"{ADMIN_BASE}/login", status_code=302)

    clean_slug = slug.strip().strip("/") or slugify(name)
    url = f"/{clean_slug}"
    with db_cursor() as cur:
        if program_id > 0:
            cur.execute(
                """
                UPDATE programs
                SET name = ?, slug = ?, url = ?, badge = ?, level = ?, short_desc = ?, description = ?, image = ?, banner_image = ?, sort_order = ?, updated_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """,
                (name.strip(), clean_slug, url, badge.strip(), level.strip(), short_desc.strip(), description.strip(), image.strip(), banner_image.strip(), sort_order, program_id),
            )
            action_msg = f"Program+{name.strip().replace(' ', '+')}+Updated"
        else:
            cur.execute(
                """
                INSERT INTO programs (name, slug, url, badge, level, short_desc, description, image, banner_image, sort_order, featured, status)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, 1)
                """,
                (name.strip(), clean_slug, url, badge.strip(), level.strip(), short_desc.strip(), description.strip(), image.strip(), banner_image.strip(), sort_order),
            )
            action_msg = f"New+Program+{name.strip().replace(' ', '+')}+Created"

    return RedirectResponse(url=f"{ADMIN_BASE}?tab=pages&msg={action_msg}", status_code=302)


@router.post(f"{ADMIN_BASE}/programs/delete")
async def admin_delete_program(request: Request, program_id: int = Form(...)):
    if not is_authenticated(request):
        return RedirectResponse(url=f"{ADMIN_BASE}/login", status_code=302)
    with db_cursor() as cur:
        cur.execute("DELETE FROM programs WHERE id = ?", (program_id,))
    return RedirectResponse(url=f"{ADMIN_BASE}?tab=pages&msg=Program+Deleted", status_code=302)


@router.post(f"{ADMIN_BASE}/pages/save")
async def admin_save_custom_page(
    request: Request,
    page_id: int = Form(0),
    title: str = Form(...),
    slug: str = Form(""),
    meta_title: str = Form(""),
    meta_description: str = Form(""),
    hero_image: str = Form("/wp-content/uploads/2019/05/Slide-1.jpg"),
    content: str = Form(""),
):
    if not is_authenticated(request):
        return RedirectResponse(url=f"{ADMIN_BASE}/login", status_code=302)

    clean_slug = slug.strip().strip("/") or slugify(title)
    m_title = meta_title.strip() or f"{title.strip()} | St. Pete Brazilian Jiu-Jitsu"
    with db_cursor() as cur:
        if page_id > 0:
            cur.execute(
                """
                UPDATE pages
                SET title = ?, slug = ?, meta_title = ?, meta_description = ?, hero_image = ?, content = ?, updated_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """,
                (title.strip(), clean_slug, m_title, meta_description.strip(), hero_image.strip(), content.strip(), page_id),
            )
            action_msg = f"Page+{title.strip().replace(' ', '+')}+Updated"
        else:
            cur.execute(
                """
                INSERT INTO pages (title, slug, meta_title, meta_description, hero_image, content, template, status)
                VALUES (?, ?, ?, ?, ?, ?, 'page_custom.html', 1)
                """,
                (title.strip(), clean_slug, m_title, meta_description.strip(), hero_image.strip(), content.strip()),
            )
            action_msg = f"New+Page+/{clean_slug}+Created"

    return RedirectResponse(url=f"{ADMIN_BASE}?tab=pages&msg={action_msg}", status_code=302)


@router.post(f"{ADMIN_BASE}/pages/delete")
async def admin_delete_custom_page(request: Request, page_id: int = Form(...)):
    if not is_authenticated(request):
        return RedirectResponse(url=f"{ADMIN_BASE}/login", status_code=302)
    with db_cursor() as cur:
        cur.execute("DELETE FROM pages WHERE id = ?", (page_id,))
    return RedirectResponse(url=f"{ADMIN_BASE}?tab=pages&msg=Page+Deleted", status_code=302)


@router.post(f"{ADMIN_BASE}/lineage/save")
async def admin_save_lineage(
    request: Request,
    entry_id: int = Form(0),
    generation_badge: str = Form(...),
    name: str = Form(...),
    image: str = Form("/static/images/logo-medallion.png"),
    bio: str = Form(""),
    sort_order: int = Form(1),
):
    if not is_authenticated(request):
        return RedirectResponse(url=f"{ADMIN_BASE}/login", status_code=302)
    with db_cursor() as cur:
        if entry_id > 0:
            cur.execute(
                "UPDATE lineage_entries SET generation_badge = ?, name = ?, image = ?, bio = ?, sort_order = ? WHERE id = ?",
                (generation_badge.strip(), name.strip(), image.strip(), bio.strip(), sort_order, entry_id),
            )
        else:
            cur.execute(
                "INSERT INTO lineage_entries (generation_badge, name, image, bio, sort_order, status) VALUES (?, ?, ?, ?, ?, 1)",
                (generation_badge.strip(), name.strip(), image.strip(), bio.strip(), sort_order),
            )
    return RedirectResponse(url=f"{ADMIN_BASE}?tab=pages&msg=Lineage+Entry+Saved", status_code=302)


@router.post(f"{ADMIN_BASE}/lineage/delete")
async def admin_delete_lineage(request: Request, entry_id: int = Form(...)):
    if not is_authenticated(request):
        return RedirectResponse(url=f"{ADMIN_BASE}/login", status_code=302)
    with db_cursor() as cur:
        cur.execute("DELETE FROM lineage_entries WHERE id = ?", (entry_id,))
    return RedirectResponse(url=f"{ADMIN_BASE}?tab=pages&msg=Lineage+Entry+Removed", status_code=302)


@router.post(f"{ADMIN_BASE}/faqs/save")
async def admin_save_faq(
    request: Request,
    faq_id: int = Form(0),
    question: str = Form(...),
    answer: str = Form(...),
    sort_order: int = Form(1),
):
    if not is_authenticated(request):
        return RedirectResponse(url=f"{ADMIN_BASE}/login", status_code=302)
    with db_cursor() as cur:
        if faq_id > 0:
            cur.execute(
                "UPDATE faqs SET question = ?, answer = ?, sort_order = ? WHERE id = ?",
                (question.strip(), answer.strip(), sort_order, faq_id),
            )
        else:
            cur.execute(
                "INSERT INTO faqs (question, answer, sort_order, status) VALUES (?, ?, ?, 1)",
                (question.strip(), answer.strip(), sort_order),
            )
    return RedirectResponse(url=f"{ADMIN_BASE}?tab=pages&msg=FAQ+Saved", status_code=302)


@router.post(f"{ADMIN_BASE}/faqs/delete")
async def admin_delete_faq(request: Request, faq_id: int = Form(...)):
    if not is_authenticated(request):
        return RedirectResponse(url=f"{ADMIN_BASE}/login", status_code=302)
    with db_cursor() as cur:
        cur.execute("DELETE FROM faqs WHERE id = ?", (faq_id,))
    return RedirectResponse(url=f"{ADMIN_BASE}?tab=pages&msg=FAQ+Removed", status_code=302)


# =====================================================================
# PHOTO GALLERIES CRUD
# =====================================================================
@router.post(f"{ADMIN_BASE}/galleries/save")
async def admin_save_gallery(
    request: Request,
    gallery_id: int = Form(0),
    title: str = Form(...),
    slug: str = Form(""),
    description: str = Form(""),
    cover_image: str = Form(""),
    sort_order: int = Form(1),
):
    if not is_authenticated(request):
        return RedirectResponse(url=f"{ADMIN_BASE}/login", status_code=302)

    clean_slug = slug.strip().strip("/") or slugify(title)
    with db_cursor() as cur:
        if gallery_id > 0:
            cur.execute(
                "UPDATE galleries SET title = ?, slug = ?, description = ?, cover_image = ?, sort_order = ? WHERE id = ?",
                (title.strip(), clean_slug, description.strip(), cover_image.strip(), sort_order, gallery_id),
            )
        else:
            cur.execute(
                """
                INSERT INTO galleries (title, slug, category_slug, category_name, description, cover_image, photo_count, sort_order, status)
                VALUES (?, ?, 'st-pete-bjj', 'St. Pete BJJ', ?, ?, 0, ?, 1)
                """,
                (title.strip(), clean_slug, description.strip(), cover_image.strip() or "/wp-content/uploads/2019/05/Slide-1.jpg", sort_order),
            )
    return RedirectResponse(url=f"{ADMIN_BASE}?tab=galleries&msg=Gallery+Saved", status_code=302)


@router.post(f"{ADMIN_BASE}/galleries/photos/add")
async def admin_add_gallery_photo(
    request: Request,
    gallery_id: int = Form(...),
    image_url: str = Form(...),
    title: str = Form(""),
):
    if not is_authenticated(request):
        return RedirectResponse(url=f"{ADMIN_BASE}/login", status_code=302)
    urls = [u.strip() for u in image_url.split(",") if u.strip()]
    with db_cursor() as cur:
        for u in urls:
            cur.execute(
                "INSERT INTO gallery_photos (gallery_id, title, image_url, sort_order) VALUES (?, ?, ?, 10)",
                (gallery_id, title.strip() or "St. Pete BJJ Training", u),
            )
        cur.execute("SELECT COUNT(*) AS c FROM gallery_photos WHERE gallery_id = ?", (gallery_id,))
        cnt = cur.fetchone()["c"]
        cur.execute("UPDATE galleries SET photo_count = ? WHERE id = ?", (cnt, gallery_id))
    return RedirectResponse(url=f"{ADMIN_BASE}?tab=galleries&msg=Added+{len(urls)}+Photo(s)+to+Gallery", status_code=302)


@router.post(f"{ADMIN_BASE}/galleries/photos/delete")
async def admin_delete_gallery_photo(
    request: Request,
    photo_id: int = Form(...),
    gallery_id: int = Form(...),
):
    if not is_authenticated(request):
        return RedirectResponse(url=f"{ADMIN_BASE}/login", status_code=302)
    with db_cursor() as cur:
        cur.execute("DELETE FROM gallery_photos WHERE id = ?", (photo_id,))
        cur.execute("SELECT COUNT(*) AS c FROM gallery_photos WHERE gallery_id = ?", (gallery_id,))
        cnt = cur.fetchone()["c"]
        cur.execute("UPDATE galleries SET photo_count = ? WHERE id = ?", (cnt, gallery_id))
    return RedirectResponse(url=f"{ADMIN_BASE}?tab=galleries&msg=Photo+Removed+from+Gallery", status_code=302)


# =====================================================================
# MEMBERSHIPS CRUD
# =====================================================================
@router.post(f"{ADMIN_BASE}/memberships/update")
async def admin_update_membership(
    request: Request,
    membership_id: int = Form(0),
    name: str = Form(...),
    price_display: str = Form(...),
    billing_period: str = Form(""),
    badge: str = Form(""),
    description: str = Form(""),
    external_url: str = Form(""),
):
    if not is_authenticated(request):
        return RedirectResponse(url=f"{ADMIN_BASE}/login", status_code=302)
    with db_cursor() as cur:
        if membership_id > 0:
            cur.execute(
                """
                UPDATE memberships
                SET name = ?, price_display = ?, billing_period = ?, badge = ?, description = ?, external_url = ?
                WHERE id = ?
                """,
                (name.strip(), price_display.strip(), billing_period.strip(), badge.strip(), description.strip(), external_url.strip(), membership_id),
            )
        else:
            cur.execute(
                """
                INSERT INTO memberships (name, slug, category, price_display, billing_period, badge, description, features_json, external_url, featured, sort_order, status)
                VALUES (?, ?, 'membership', ?, ?, ?, ?, '[]', ?, 0, 10, 1)
                """,
                (name.strip(), slugify(name), price_display.strip(), billing_period.strip(), badge.strip(), description.strip(), external_url.strip()),
            )
    return RedirectResponse(url=f"{ADMIN_BASE}?tab=memberships&msg=Membership+Rate+Saved", status_code=302)


@router.post(f"{ADMIN_BASE}/memberships/delete")
async def admin_delete_membership(request: Request, membership_id: int = Form(...)):
    if not is_authenticated(request):
        return RedirectResponse(url=f"{ADMIN_BASE}/login", status_code=302)
    with db_cursor() as cur:
        cur.execute("DELETE FROM memberships WHERE id = ?", (membership_id,))
    return RedirectResponse(url=f"{ADMIN_BASE}?tab=memberships&msg=Membership+Rate+Deleted", status_code=302)


# =====================================================================
# SITE SETTINGS & SOCIAL MEDIA MANAGER
# =====================================================================
@router.post(f"{ADMIN_BASE}/site-settings/save")
async def admin_save_site_settings(request: Request):
    if not is_authenticated(request):
        return RedirectResponse(url=f"{ADMIN_BASE}/login", status_code=302)

    form = await request.form()
    keys = [
        "site_name",
        "tagline",
        "phone",
        "phone_vanity",
        "email_contact",
        "email_quotes",
        "address",
        "logo_url",
        "favicon_url",
        "waiver_url",
        "google_maps_url",
        "google_rating",
        "google_reviews_count",
        "facebook_url",
        "instagram_url",
        "youtube_url",
        "tiktok_url",
        "twitter_url",
        "yelp_url",
        "linkedin_url",
        "recaptcha_site_key",
        "recaptcha_secret_key",
        "smtp_host",
        "smtp_port",
        "smtp_encryption",
        "smtp_user",
        "smtp_pass",
        "smtp_from_email",
        "smtp_from_name",
        "email_auto_reply_enabled",
    ]
    for k in keys:
        if k in form:
            val = str(form.get(k) or "").strip()
            if k in ("smtp_pass", "recaptcha_secret_key") and val.startswith("••••"):
                continue
            update_site_setting(k, val)

    # Process dynamic custom social media links (custom_social_name[] and custom_social_url[])
    names = form.getlist("custom_social_name")
    urls = form.getlist("custom_social_url")
    extras = []
    for n, u in zip(names, urls):
        n_clean = str(n).strip()
        u_clean = str(u).strip()
        if n_clean and u_clean:
            extras.append({"name": n_clean, "url": u_clean})
    update_site_setting("extra_socials_json", json.dumps(extras))

    return RedirectResponse(url=f"{ADMIN_BASE}?tab=settings&msg=Site+Settings+%26+Social+Media+Links+Saved", status_code=302)


# =====================================================================
# SECURITY & BACKUPS
# =====================================================================
@router.post(f"{ADMIN_BASE}/settings/update")
async def admin_update_settings(
    request: Request,
    phone: str = Form("(727) 619-4255"),
    email_contact: str = Form("info@stpetebjj.com"),
    email_quotes: str = Form("info@stpetebjj.com, camaraogb@gmail.com, wmdanielwatson@gmail.com"),
    address: str = Form("5540 Haines Rd N, St. Petersburg, FL 33714"),
    geo_block_enabled: str = Form("0"),
    geo_allowed_countries: str = Form("US, CA, MX, PR"),
    geo_allow_search_bots: str = Form("0"),
    waf_block_scanners: str = Form("0"),
    geo_ip_whitelist: str = Form(""),
    geo_ip_blacklist: str = Form(""),
    recaptcha_site_key: str = Form(""),
    recaptcha_secret_key: str = Form(""),
    stripe_enabled: str = Form("0"),
    stripe_publishable_key: str = Form(""),
    stripe_secret_key: str = Form(""),
):
    if not is_authenticated(request):
        return RedirectResponse(url=f"{ADMIN_BASE}/login", status_code=302)

    updates = {
        "phone": phone.strip(),
        "email_contact": email_contact.strip(),
        "email_quotes": email_quotes.strip(),
        "address": address.strip(),
        "geo_block_enabled": "1" if geo_block_enabled == "1" else "0",
        "geo_allowed_countries": geo_allowed_countries.strip(),
        "geo_allow_search_bots": "1" if geo_allow_search_bots == "1" else "0",
        "waf_block_scanners": "1" if waf_block_scanners == "1" else "0",
        "geo_ip_whitelist": geo_ip_whitelist.strip(),
        "geo_ip_blacklist": geo_ip_blacklist.strip(),
        "recaptcha_site_key": recaptcha_site_key.strip(),
        "recaptcha_secret_key": recaptcha_secret_key.strip(),
        "stripe_enabled": "1" if stripe_enabled == "1" else "0",
        "stripe_publishable_key": stripe_publishable_key.strip(),
        "stripe_secret_key": stripe_secret_key.strip(),
    }
    for k, v in updates.items():
        if k in ("recaptcha_secret_key", "stripe_secret_key") and v.startswith("••••"):
            continue
        update_site_setting(k, v)

    return RedirectResponse(url=f"{ADMIN_BASE}?tab=security&msg=Security+Settings+Saved", status_code=302)


@router.post(f"{ADMIN_BASE}/security/ban-ip")
async def admin_ban_ip(
    request: Request,
    ip_address: str = Form(...),
    reason: str = Form("Manually banned by admin"),
):
    if not is_authenticated(request):
        return RedirectResponse(url=f"{ADMIN_BASE}/login", status_code=302)
    admin_user = request.session.get("admin_user") or "admin"
    ok = ban_ip(ip_address.strip(), reason=reason.strip() or "Manually banned by admin", failed_attempts=0, banned_by=admin_user)
    msg = f"Banned+IP+{quote_plus(ip_address.strip())}" if ok else "Invalid+IP+address"
    return RedirectResponse(url=f"{ADMIN_BASE}?tab=security&msg={msg}", status_code=302)


@router.post(f"{ADMIN_BASE}/security/unban-ip")
async def admin_unban_ip(
    request: Request,
    ip_address: str = Form(...),
):
    if not is_authenticated(request):
        return RedirectResponse(url=f"{ADMIN_BASE}/login", status_code=302)
    clean_ip = ip_address.strip()
    unban_ip(clean_ip)
    _LOGIN_FAIL_BUCKETS.pop(clean_ip, None)
    return RedirectResponse(url=f"{ADMIN_BASE}?tab=security&msg=Unbanned+IP+{quote_plus(clean_ip)}", status_code=302)


@router.post(f"{ADMIN_BASE}/backups/create")
async def admin_create_backup(request: Request):
    if not is_authenticated(request):
        return RedirectResponse(url=f"{ADMIN_BASE}/login", status_code=302)
    info = create_backup_archive()
    return RedirectResponse(
        url=f"{ADMIN_BASE}?tab=backups&msg=Backup+Created:+{info['filename']}",
        status_code=302,
    )


@router.get(f"{ADMIN_BASE}/backups/download/{{filename}}")
async def admin_download_backup(request: Request, filename: str):
    if not is_authenticated(request):
        return RedirectResponse(url=f"{ADMIN_BASE}/login", status_code=302)
    safe_name = filename.replace("/", "").replace("\\", "")
    fp = BACKUPS_DIR / safe_name
    if not fp.exists():
        return RedirectResponse(url=f"{ADMIN_BASE}?tab=backups", status_code=302)
    return FileResponse(path=str(fp), filename=safe_name, media_type="application/zip")


# =====================================================================
# AI CHAT SUPPORT AGENT — PROVIDER / MODEL FETCHER & SETTINGS
# =====================================================================
@router.get(f"{ADMIN_BASE}/ai/models")
async def admin_get_ai_models(request: Request, provider: str = "gemini", api_key: str = ""):
    if not is_authenticated(request):
        return JSONResponse({"ok": False, "error": "Unauthorized"}, status_code=401)
    result = fetch_compatible_models(provider=provider, api_key_override=api_key)
    result["ok"] = True
    return JSONResponse(result)


@router.post(f"{ADMIN_BASE}/ai/models")
async def admin_post_ai_models(request: Request):
    if not is_authenticated(request):
        return JSONResponse({"ok": False, "error": "Unauthorized"}, status_code=401)
    body = await request.json()
    provider = body.get("provider", "gemini")
    api_key = body.get("api_key", "")
    result = fetch_compatible_models(provider=provider, api_key_override=api_key)
    result["ok"] = True
    return JSONResponse(result)


@router.post(f"{ADMIN_BASE}/ai/save")
async def admin_save_ai_settings(
    request: Request,
    ai_enabled: str = Form("false"),
    ai_provider: str = Form("gemini"),
    ai_model: str = Form(settings.CHAT_GEMINI_DEFAULT_MODEL),
    ai_max_messages_per_session: str = Form("15"),
    ai_max_messages_per_ip_day: str = Form("40"),
    ai_gemini_key: str = Form(""),
    ai_openai_key: str = Form(""),
    ai_anthropic_key: str = Form(""),
    ai_xai_key: str = Form(""),
    ai_deepseek_key: str = Form(""),
    ai_openrouter_key: str = Form(""),
    ai_custom_instructions: str = Form(""),
):
    if not is_authenticated(request):
        return RedirectResponse(url=f"{ADMIN_BASE}/login", status_code=302)

    update_site_setting("ai_enabled", "true" if ai_enabled == "true" else "false")
    update_site_setting("ai_provider", ai_provider.strip().lower())
    update_site_setting("ai_model", ai_model.strip())
    update_site_setting("ai_max_messages_per_session", ai_max_messages_per_session.strip() or "15")
    update_site_setting("ai_max_messages_per_ip_day", ai_max_messages_per_ip_day.strip() or "40")
    update_site_setting("ai_custom_instructions", ai_custom_instructions.strip())

    # Update API keys (allowing blank to clear or keeping existing if masked)
    key_fields = {
        "ai_gemini_key": ai_gemini_key.strip(),
        "ai_openai_key": ai_openai_key.strip(),
        "ai_anthropic_key": ai_anthropic_key.strip(),
        "ai_xai_key": ai_xai_key.strip(),
        "ai_deepseek_key": ai_deepseek_key.strip(),
        "ai_openrouter_key": ai_openrouter_key.strip(),
    }
    for k, val in key_fields.items():
        if not val.startswith("••••"):
            update_site_setting(k, val)

    return RedirectResponse(
        url=f"{ADMIN_BASE}?tab=ai-agent&msg=AI+Chat+Provider+(+{ai_provider.upper()}+/+Model:+{ai_model.strip()}+)+Saved+to+Database",
        status_code=302,
    )


@router.post(f"{ADMIN_BASE}/ai/sessions/unlock")
async def admin_unlock_ai_session(request: Request, session_id: str = Form(...)):
    if not is_authenticated(request):
        return RedirectResponse(url=f"{ADMIN_BASE}/login", status_code=302)
    with db_cursor() as cur:
        cur.execute(
            "UPDATE ai_chat_sessions SET terminated = 0, termination_reason = '', messages_count = 0, updated_at = CURRENT_TIMESTAMP WHERE session_id = ?",
            (session_id,),
        )
    return RedirectResponse(url=f"{ADMIN_BASE}?tab=ai-agent&msg=Chat+Session+Unlocked+%26+Reset", status_code=302)


@router.post(f"{ADMIN_BASE}/ai/sessions/delete")
async def admin_delete_ai_session(request: Request, session_id: str = Form(...)):
    if not is_authenticated(request):
        return RedirectResponse(url=f"{ADMIN_BASE}/login", status_code=302)
    with db_cursor() as cur:
        cur.execute("DELETE FROM ai_chat_messages WHERE session_id = ?", (session_id,))
        cur.execute("DELETE FROM ai_chat_sessions WHERE session_id = ?", (session_id,))
    return RedirectResponse(url=f"{ADMIN_BASE}?tab=ai-agent&msg=Chat+Session+Deleted", status_code=302)


# =====================================================================
# ADMIN USERS MANAGEMENT CRUD
# =====================================================================
@router.post(f"{ADMIN_BASE}/users/create")
async def admin_create_user(
    request: Request,
    display_name: str = Form(""),
    email: str = Form(...),
    username: str = Form(""),
    role: str = Form("admin"),
    password: str = Form(...),
):
    if not is_authenticated(request):
        return RedirectResponse(url=f"{ADMIN_BASE}/login", status_code=302)

    clean_email = email.strip().lower()
    clean_username = (username.strip() or clean_email).strip()
    clean_role = role.strip().lower() if role.strip().lower() in ("admin", "editor") else "admin"
    if not clean_username or len(password.strip()) < 8:
        return RedirectResponse(
            url=f"{ADMIN_BASE}?tab=users&msg={quote_plus('Error: Username/email required and password must be at least 8 characters.')}",
            status_code=302,
        )

    pw_hash = hash_password(password.strip())
    try:
        with db_cursor() as cur:
            cur.execute(
                """
                INSERT INTO users (username, email, display_name, password_hash, role, is_active, failed_attempts)
                VALUES (?, ?, ?, ?, ?, 1, 0)
                """,
                (clean_username, clean_email, display_name.strip(), pw_hash, clean_role),
            )
    except Exception:
        return RedirectResponse(
            url=f"{ADMIN_BASE}?tab=users&msg={quote_plus('Error: A user with that username already exists.')}",
            status_code=302,
        )

    return RedirectResponse(
        url=f"{ADMIN_BASE}?tab=users&msg={quote_plus(f'Admin user {clean_username} created successfully.')}",
        status_code=302,
    )


@router.post(f"{ADMIN_BASE}/users/update")
async def admin_update_user(
    request: Request,
    user_id: int = Form(...),
    display_name: str = Form(""),
    email: str = Form(""),
    role: str = Form("admin"),
    is_active: str = Form("1"),
    new_password: str = Form(""),
):
    if not is_authenticated(request):
        return RedirectResponse(url=f"{ADMIN_BASE}/login", status_code=302)

    current_user = (request.session.get("admin_user") or "").lower()
    active_int = 1 if is_active == "1" else 0
    clean_role = role.strip().lower() if role.strip().lower() in ("admin", "editor") else "admin"

    with db_cursor() as cur:
        cur.execute("SELECT id, username FROM users WHERE id = ?", (user_id,))
        target = cur.fetchone()
        if not target:
            return RedirectResponse(url=f"{ADMIN_BASE}?tab=users&msg=User+not+found", status_code=302)

        # Prevent disabling your own active session
        if target["username"].lower() == current_user and active_int == 0:
            return RedirectResponse(
                url=f"{ADMIN_BASE}?tab=users&msg={quote_plus('Error: You cannot disable your own currently signed-in account.')}",
                status_code=302,
            )

        if new_password.strip():
            if len(new_password.strip()) < 8:
                return RedirectResponse(
                    url=f"{ADMIN_BASE}?tab=users&msg={quote_plus('Error: New password must be at least 8 characters.')}",
                    status_code=302,
                )
            cur.execute(
                """
                UPDATE users
                SET display_name = ?, email = ?, role = ?, is_active = ?, password_hash = ?, failed_attempts = 0
                WHERE id = ?
                """,
                (display_name.strip(), email.strip().lower(), clean_role, active_int, hash_password(new_password.strip()), user_id),
            )
        else:
            cur.execute(
                """
                UPDATE users
                SET display_name = ?, email = ?, role = ?, is_active = ?
                WHERE id = ?
                """,
                (display_name.strip(), email.strip().lower(), clean_role, active_int, user_id),
            )

    uname = target["username"]
    return RedirectResponse(
        url=f"{ADMIN_BASE}?tab=users&msg={quote_plus(f'Updated user {uname}.')}",
        status_code=302,
    )


@router.post(f"{ADMIN_BASE}/users/delete")
async def admin_delete_user(request: Request, user_id: int = Form(...)):
    if not is_authenticated(request):
        return RedirectResponse(url=f"{ADMIN_BASE}/login", status_code=302)

    current_user = (request.session.get("admin_user") or "").lower()
    with db_cursor() as cur:
        cur.execute("SELECT id, username, is_active FROM users WHERE id = ?", (user_id,))
        target = cur.fetchone()
        if not target:
            return RedirectResponse(url=f"{ADMIN_BASE}?tab=users&msg=User+not+found", status_code=302)
        if target["username"].lower() == current_user:
            return RedirectResponse(
                url=f"{ADMIN_BASE}?tab=users&msg={quote_plus('Error: You cannot delete your own signed-in account.')}",
                status_code=302,
            )
        cur.execute("SELECT COUNT(*) AS c FROM users WHERE is_active = 1 AND id != ?", (user_id,))
        if cur.fetchone()["c"] < 1:
            return RedirectResponse(
                url=f"{ADMIN_BASE}?tab=users&msg={quote_plus('Error: At least one active admin user must remain.')}",
                status_code=302,
            )
        cur.execute("DELETE FROM users WHERE id = ?", (user_id,))

    uname = target["username"]
    return RedirectResponse(
        url=f"{ADMIN_BASE}?tab=users&msg={quote_plus(f'Deleted admin user {uname}.')}",
        status_code=302,
    )


# =====================================================================
# MEDIA LIBRARY MANAGEMENT
# =====================================================================
@router.post(f"{ADMIN_BASE}/media/delete")
async def admin_delete_media(request: Request, filename: str = Form(...)):
    if not is_authenticated(request):
        return RedirectResponse(url=f"{ADMIN_BASE}/login", status_code=302)
    safe_name = Path(filename).name
    target = UPLOADS_DIR / "admin" / safe_name
    if target.exists() and target.is_file():
        target.unlink()
        return RedirectResponse(url=f"{ADMIN_BASE}?tab=media&msg={quote_plus(f'Deleted media file {safe_name}')}", status_code=302)
    return RedirectResponse(url=f"{ADMIN_BASE}?tab=media&msg=File+not+found", status_code=302)


# =====================================================================
# URL REDIRECTS & SEO MANAGER
# =====================================================================
@router.post(f"{ADMIN_BASE}/redirects/save")
async def admin_save_redirect(
    request: Request,
    old_path: str = Form(...),
    new_path: str = Form(...),
    http_status: int = Form(301),
):
    if not is_authenticated(request):
        return RedirectResponse(url=f"{ADMIN_BASE}/login", status_code=302)
    old_clean = "/" + old_path.strip().lstrip("/")
    new_clean = new_path.strip()
    if any(c in new_clean for c in ("\r", "\n", "\x00")) or new_clean.lower().startswith(("javascript:", "data:", "vbscript:", "//")):
        return RedirectResponse(
            url=f"{ADMIN_BASE}?tab=redirects&msg={quote_plus('Error: Invalid destination URL.')}",
            status_code=302,
        )
    if not new_clean.startswith(("http://", "https://", "/")):
        new_clean = "/" + new_clean
    if new_clean.startswith("//"):
        return RedirectResponse(
            url=f"{ADMIN_BASE}?tab=redirects&msg={quote_plus('Error: Protocol-relative redirects are not allowed.')}",
            status_code=302,
        )
    code = 302 if int(http_status) == 302 else 301
    with db_cursor() as cur:
        cur.execute(
            """
            INSERT INTO legacy_redirects (old_path, new_path, http_status, hit_count)
            VALUES (?, ?, ?, 0)
            ON CONFLICT(old_path) DO UPDATE SET new_path = excluded.new_path, http_status = excluded.http_status
            """,
            (old_clean, new_clean, code),
        )
    return RedirectResponse(url=f"{ADMIN_BASE}?tab=redirects&msg={quote_plus(f'Saved {code} redirect {old_clean} → {new_clean}')}", status_code=302)


@router.post(f"{ADMIN_BASE}/redirects/delete")
async def admin_delete_redirect(request: Request, redirect_id: int = Form(...)):
    if not is_authenticated(request):
        return RedirectResponse(url=f"{ADMIN_BASE}/login", status_code=302)
    with db_cursor() as cur:
        cur.execute("DELETE FROM legacy_redirects WHERE id = ?", (redirect_id,))
    return RedirectResponse(url=f"{ADMIN_BASE}?tab=redirects&msg=Redirect+Deleted", status_code=302)


@router.post(f"{ADMIN_BASE}/security/clear-logs")
async def admin_clear_security_logs(request: Request):
    if not is_authenticated(request):
        return RedirectResponse(url=f"{ADMIN_BASE}/login", status_code=302)
    with db_cursor() as cur:
        cur.execute("DELETE FROM security_events")
    return RedirectResponse(url=f"{ADMIN_BASE}?tab=security&msg=Security+Event+Logs+Cleared", status_code=302)

