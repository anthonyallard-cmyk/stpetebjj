import html
import ipaddress
from urllib.parse import urlparse
from fastapi import Request
from fastapi.responses import RedirectResponse, HTMLResponse, JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware
from app.config import settings
from app.database import db_cursor
from app.services.geo_security import evaluate_request_security, log_security_event


PAGE_ID_MAP_LEGACY = {
    "11": "/contact",
    "46": "/news",
    "280": "/qa",
    "302": "/staff",
    "1130": "/brazilian-jiu-jitsu-class-schedule-saint-petersburg-florida-2",
    "1214": "/st-pete-bjj-photo-galleries",
    "1216": "/",
    "1230": "/st-pete-jiu-jitsu-professors",
    "1308": "/fundamentals-classes",
    "1317": "/advanced-classes",
    "1408": "/membership",
    "1447": "/upcoming-schedule",
    "1786": "/memberships",
}

PAGE_ID_MAP_REVE = {
    "11": "/contact",
    "46": "/",
    "280": "/faq",
    "302": "/instructors",
    "1130": "/schedule",
    "1214": "/life-on-the-mats",
    "1216": "/",
    "1230": "/instructors",
    "1308": "/fundamentals",
    "1317": "/advanced",
    "1408": "/memberships",
    "1447": "/schedule",
    "1786": "/memberships",
}

PAGE_ID_MAP = PAGE_ID_MAP_REVE if settings.REVE_ROOT_MODE else PAGE_ID_MAP_LEGACY

CSP_POLICY = (
    "default-src 'self'; "
    "script-src 'self' 'unsafe-inline' 'unsafe-eval' https://cdn.tailwindcss.com https://cdn.jsdelivr.net https://www.google.com https://www.gstatic.com https://www.recaptcha.net https://*.zenplanner.com; "
    "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com https://cdn.jsdelivr.net https://*.zenplanner.com; "
    "font-src 'self' https://fonts.gstatic.com data:; "
    "img-src 'self' data: blob: https:; "
    "frame-src 'self' https://www.google.com https://www.recaptcha.net https://*.zenplanner.com; "
    "connect-src 'self' https://www.google.com https://www.recaptcha.net https://cdn.jsdelivr.net https://*.zenplanner.com; "
    "object-src 'none'; "
    "base-uri 'self'; "
    "frame-ancestors 'self'"
)


def get_client_ip(request: Request) -> str:
    """Extract verified client IP strictly from local Nginx reverse proxy headers or socket peer."""
    peer_host = request.client.host if request.client and request.client.host else "127.0.0.1"
    try:
        peer_ip = ipaddress.ip_address(peer_host)
        is_trusted_peer = peer_ip.is_private or peer_ip.is_loopback
    except ValueError:
        is_trusted_peer = False

    if is_trusted_peer:
        for hdr in ("x-real-ip", "x-forwarded-for"):
            val = request.headers.get(hdr)
            if val:
                candidate = val.split(",")[0].strip()
                try:
                    ipaddress.ip_address(candidate)
                    return candidate
                except ValueError:
                    continue
    return peer_host


def is_same_origin_request(request: Request) -> bool:
    """Strict same-origin check for mutating requests (CSRF defense)."""
    if request.method.upper() in ("GET", "HEAD", "OPTIONS"):
        return True
    fetch_site = (request.headers.get("sec-fetch-site") or "").strip().lower()
    if fetch_site and fetch_site not in ("same-origin", "none"):
        return False

    def _norm_host(h: str) -> str:
        try:
            return (urlparse(h if "//" in h else f"//{h}").hostname or "").lower()
        except ValueError:
            return ""

    req_hosts = {_norm_host(h.split(",")[0].strip()) for h in (request.headers.get("host"), request.headers.get("x-forwarded-host")) if h}
    req_hosts.discard("")

    origin = (request.headers.get("origin") or "").strip()
    if origin:
        return _norm_host(origin) in req_hosts

    referer = (request.headers.get("referer") or "").strip()
    if referer:
        return _norm_host(referer) in req_hosts

    return fetch_site == "same-origin"


def _is_safe_redirect_target(target: str) -> bool:
    if not target:
        return False
    if target.startswith("/") and not target.startswith("//") and not target.startswith("/\\"):
        return True
    base = settings.BASE_URL.rstrip("/").lower()
    if base and target.lower().startswith(f"{base}/"):
        return True
    return False


def _apply_security_headers(response, request: Request, path: str):
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "SAMEORIGIN"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=(), payment=()"
    if "Content-Security-Policy" not in response.headers:
        response.headers["Content-Security-Policy"] = CSP_POLICY

    scheme = (request.headers.get("x-forwarded-proto") or request.url.scheme or "").lower()
    if scheme == "https":
        response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"

    if path.startswith(settings.ADMIN_PATH):
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, private"
        response.headers["X-Robots-Tag"] = "noindex, nofollow"
    elif path.startswith("/static/images/opt/"):
        response.headers.setdefault("Cache-Control", "public, max-age=31536000, immutable")
    elif path.startswith("/static/") or path.startswith("/wp-content/"):
        response.headers.setdefault("Cache-Control", "public, max-age=604800")
    elif settings.STAGING_NOINDEX:
        response.headers["X-Robots-Tag"] = "noindex, nofollow"
    return response


class CanonicalAndSecurityMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        host_header = request.headers.get("host", "")
        hostname = host_header.split(":")[0].lower()
        port_part = f":{host_header.split(':')[1]}" if ":" in host_header and host_header.split(":")[1].isdigit() else ""
        raw_path = request.url.path or "/"
        query = request.url.query

        # Collapse protocol-relative leading slashes (//evil.com/ -> /evil.com/)
        if raw_path.startswith("//") or raw_path.startswith("/\\"):
            clean_collapsed = "/" + raw_path.lstrip("/\\")
            target = f"{clean_collapsed}?{query}" if query else clean_collapsed
            return _apply_security_headers(RedirectResponse(url=target, status_code=301), request, clean_collapsed)

        path = raw_path

        # 1. Canonical www. redirect for root domains
        if hostname in ("stpetebrazilianjiujitsu.test", "stpetebjj.com"):
            target_host = f"www.{hostname}{port_part}"
            scheme = "https" if hostname.endswith(".com") else request.headers.get("x-forwarded-proto", request.url.scheme)
            target_url = f"{scheme}://{target_host}{path}"
            if query:
                target_url += f"?{query}"
            return _apply_security_headers(RedirectResponse(url=target_url, status_code=301), request, path)

        # 2. Geo-IP & WAF Security Check (never trusts X-Test-Client-IP or CF-Connecting-IP)
        if not path.startswith("/static/") and not path.startswith("/wp-content/"):
            client_ip = get_client_ip(request)
            ua = request.headers.get("user-agent", "")
            allowed, reason, country = evaluate_request_security(client_ip, path, ua)
            if not allowed:
                log_security_event(client_ip, country, path, reason or "Blocked", ua)
                resp = HTMLResponse(
                    content=f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><title>403 Access Restricted — St. Pete BJJ</title>
<style>body{{background:#09090B;color:#FAFAFA;font-family:system-ui,sans-serif;display:flex;align-items:center;justify-content:center;height:100vh;margin:0;text-align:center}}
.box{{max-width:480px;padding:36px;background:#18181B;border:1px solid #27272A;border-top:4px solid #CE1E36;border-radius:16px}}
h1{{margin:0 0 12px;font-size:22px;color:#FFFFFF}}p{{color:#A1A1AA;font-size:14px;line-height:1.6}}</style></head>
<body><div class="box"><h1>Access Restricted</h1>
<p>Your connection ({html.escape(country)}) was blocked by our automated security firewall ({html.escape(reason or 'Policy')}). If you are in the United States and believe this is an error, please call or text (727) 619-4255.</p>
</div></body></html>""",
                    status_code=403,
                )
                return _apply_security_headers(resp, request, path)

        # 3. Central CSRF Same-Origin Protection for all Admin mutating routes
        if path.startswith(settings.ADMIN_PATH) and request.method.upper() not in ("GET", "HEAD", "OPTIONS"):
            if not is_same_origin_request(request):
                return _apply_security_headers(
                    JSONResponse({"ok": False, "error": "Cross-origin admin request blocked (CSRF protection)."}, status_code=403),
                    request,
                    path,
                )

        # 4. Legacy WordPress ?page_id=... redirects
        if path == "/" and "page_id" in request.query_params:
            pid = request.query_params.get("page_id", "").strip()
            active_page_map = PAGE_ID_MAP_REVE if settings.REVE_ROOT_MODE else PAGE_ID_MAP_LEGACY
            if pid in active_page_map:
                return _apply_security_headers(RedirectResponse(url=active_page_map[pid], status_code=301), request, path)

        # 5. Trailing slash normalization (except root '/')
        if len(path) > 1 and path.endswith("/") and not path.startswith("/static/") and not path.startswith("/wp-content/"):
            clean_path = "/" + path.strip("/")
            target = f"{clean_path}?{query}" if query else clean_path
            return _apply_security_headers(RedirectResponse(url=target, status_code=301), request, path)

        # 6. Check Legacy Redirects table
        if not path.startswith("/static/") and not path.startswith("/wp-content/") and not path.startswith("/api/") and not path.startswith(settings.ADMIN_PATH):
            try:
                with db_cursor() as cur:
                    cur.execute(
                        "SELECT id, new_path, http_status FROM legacy_redirects WHERE old_path = ?",
                        (path,),
                    )
                    row = cur.fetchone()
                    if row and _is_safe_redirect_target(row["new_path"]):
                        cur.execute(
                            "UPDATE legacy_redirects SET hit_count = hit_count + 1 WHERE id = ?",
                            (row["id"],),
                        )
                        code = 302 if int(row["http_status"] or 301) == 302 else 301
                        return _apply_security_headers(RedirectResponse(url=row["new_path"], status_code=code), request, path)
            except Exception:
                pass

        response = await call_next(request)
        return _apply_security_headers(response, request, path)
