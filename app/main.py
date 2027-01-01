from contextlib import asynccontextmanager
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from starlette.middleware.sessions import SessionMiddleware
from app.config import settings, STATIC_DIR, UPLOADS_DIR, DB_PATH
from app.database import ensure_cms_schema
from app.middleware import CanonicalAndSecurityMiddleware
from app.routers import sitemap, quote, admin, chat, revd, reve, frontend
from app.services.geo_security import load_geo_db


@asynccontextmanager
async def lifespan(app: FastAPI):
    if not DB_PATH.exists():
        from scripts.build_db import init_db
        init_db()
    ensure_cms_schema()
    load_geo_db()
    yield


app = FastAPI(
    title="St. Pete Brazilian Jiu-Jitsu",
    description="Premier Brazilian Jiu-Jitsu, No-Gi Submission Grappling & Self-Defense Academy in St. Petersburg, FL",
    version="2.0.0",
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
)

# Mount static assets and preserve 100% of /wp-content/uploads/... URLs
STATIC_DIR.mkdir(parents=True, exist_ok=True)
UPLOADS_DIR.mkdir(parents=True, exist_ok=True)

app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
app.mount("/wp-content/uploads", StaticFiles(directory=str(UPLOADS_DIR)), name="wp_uploads")

class HeadMethodMiddleware:
    """Pure ASGI middleware allowing HEAD requests on GET routes cleanly (200 + empty body instead of 405)."""

    def __init__(self, asgi_app):
        self.app = asgi_app

    async def __call__(self, scope, receive, send):
        if scope.get("type") == "http" and scope.get("method") == "HEAD":
            get_scope = dict(scope, method="GET")
            body_sent = False

            async def send_no_body(message):
                nonlocal body_sent
                if message["type"] == "http.response.body":
                    if not body_sent:
                        body_sent = True
                        await send({"type": "http.response.body", "body": b"", "more_body": False})
                else:
                    await send(message)

            await self.app(get_scope, receive, send_no_body)
            return
        await self.app(scope, receive, send)


# Middleware
app.add_middleware(HeadMethodMiddleware)
app.add_middleware(CanonicalAndSecurityMiddleware)
app.add_middleware(
    SessionMiddleware,
    secret_key=settings.SECRET_KEY,
    max_age=86400 * 7,
    same_site="lax",
    https_only=(settings.ENV.strip().lower() not in ("development", "dev", "local", "test")),
)

# Routers
app.include_router(sitemap.router)
app.include_router(quote.router)
app.include_router(admin.router)
app.include_router(chat.router)
if settings.REVE_ROOT_MODE:
    app.include_router(reve.router)
    app.include_router(reve.root_legacy_router)
else:
    app.include_router(revd.router)
    app.include_router(reve.router)
    app.include_router(reve.january_router)
    app.include_router(frontend.router)
