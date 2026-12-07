import json
import re
import secrets
from urllib.parse import urlsplit

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

from app.config import settings
from app.database import db_cursor, get_site_settings
from app.middleware import get_client_ip
from app.services.ai_chat import ALLOWED_ACTIONS, process_chat_turn

router = APIRouter(prefix="/api/chat", tags=["ai_chat"])

_SESSION_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,80}$")


class ChatMessageInput(BaseModel):
    session_id: str | None = None
    message: str
    # Honeypot: hidden in the widget, so only form-filling bots ever send a value
    website: str = ""


def _valid_session_id(raw: str | None) -> str:
    sid = (raw or "").strip()
    return sid if _SESSION_ID_RE.match(sid) else f"spb-{secrets.token_hex(12)}"


def _hostname(value: str) -> str:
    value = (value or "").strip().lower()
    if not value:
        return ""
    netloc = urlsplit(value if "//" in value else f"//{value}").hostname or ""
    return netloc.removeprefix("www.")


def _is_same_origin(request: Request) -> bool:
    """Browsers send Origin (and Sec-Fetch-Site) on fetch POSTs. A cross-site one is refused;
    a request without them (non-browser) is left to the rate limits."""
    if request.headers.get("sec-fetch-site", "").lower() == "cross-site":
        return False
    origin = request.headers.get("origin")
    if not origin:
        return True
    allowed = {
        _hostname(request.headers.get("host", "")),
        _hostname(request.headers.get("x-forwarded-host", "").split(",")[0]),
        _hostname(settings.DOMAIN),
        _hostname(settings.LOCAL_DOMAIN),
        _hostname(settings.BASE_URL),
    }
    allowed.discard("")
    return _hostname(origin) in allowed


def _error_reply(message: str, status_code: int) -> JSONResponse:
    # The widget shows "reply", so errors read as a normal chat bubble
    return JSONResponse(
        {"detail": message, "reply": message, "actions": [ALLOWED_ACTIONS["contact"]], "terminated": False},
        status_code=status_code,
    )


@router.get("/session")
async def get_chat_session(request: Request, session_id: str = ""):
    site = get_site_settings()
    enabled = site.get("ai_enabled", "true").lower() == "true"
    try:
        max_per_session = max(1, int(site.get("ai_max_messages_per_session") or 15))
    except ValueError:
        max_per_session = 15

    sid = _valid_session_id(session_id)

    # Opening the widget stores nothing; the session row is created with the first message
    messages = []
    terminated = False
    reason = ""
    count = 0
    with db_cursor() as cur:
        cur.execute("SELECT * FROM ai_chat_sessions WHERE session_id = ?", (sid,))
        sess = cur.fetchone()
        if sess:
            terminated = bool(sess["terminated"])
            reason = sess["termination_reason"] or ""
            count = sess["messages_count"]
            cur.execute(
                "SELECT id, role, content, actions_json, created_at FROM ai_chat_messages WHERE session_id = ? ORDER BY id ASC LIMIT 50",
                (sid,),
            )
            for r in cur.fetchall():
                try:
                    acts = json.loads(r["actions_json"] or "[]")
                except Exception:
                    acts = []
                messages.append({
                    "id": str(r["id"]),
                    "role": r["role"],
                    "content": r["content"],
                    "actions": acts,
                })

    return {
        "enabled": enabled,
        "session_id": sid,
        "messages": messages,
        "terminated": terminated,
        "termination_reason": reason,
        "remaining_messages": 0 if terminated else max(0, max_per_session - count),
        "max_messages": max_per_session,
    }


@router.post("/message")
async def send_chat_message(payload: ChatMessageInput, request: Request):
    if not _is_same_origin(request):
        return _error_reply("This chat only works on stpetebjj.com.", 403)

    sid = _valid_session_id(payload.session_id)

    if (payload.website or "").strip():
        # Honeypot filled: answer blandly, call no AI and store nothing
        return {
            "reply": "Thanks! For anything else, please call or text us at (727) 619-4255.",
            "actions": [ALLOWED_ACTIONS["contact"]],
            "terminated": False,
            "limit_reached": False,
            "session_id": sid,
        }

    text = (payload.message or "").strip()
    if not text:
        return _error_reply("Please enter a message.", 400)
    if len(text) > settings.CHAT_MAX_MESSAGE_CHARS:
        return _error_reply(f"Please keep messages under {settings.CHAT_MAX_MESSAGE_CHARS} characters.", 400)

    ip = get_client_ip(request)
    # The provider call is blocking HTTP (up to 25 s), so it runs off the event loop
    result = await run_in_threadpool(process_chat_turn, session_id=sid, ip_address=ip, user_message=text)
    result["session_id"] = sid
    if result.pop("rate_limited", False):
        return JSONResponse(result, status_code=429)
    return result
