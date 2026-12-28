from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from app.config import TEMPLATES_DIR
from app.database import db_cursor
from app.routers.frontend import get_common_context, load_memberships

router = APIRouter(prefix="/rev-d")
templates = Jinja2Templates(directory=str(TEMPLATES_DIR))


def _revd_ctx(request: Request, active_nav: str = "", **extra) -> dict:
    ctx = get_common_context(request)
    ctx.update({
        "rev_prefix": "/rev-d",
        "active_nav": active_nav,
        "show_preview_switcher": True,
        **extra,
    })
    return ctx


@router.get("", response_class=HTMLResponse)
@router.get("/", response_class=HTMLResponse)
async def revd_home(request: Request):
    with db_cursor() as cur:
        cur.execute("SELECT * FROM instructors WHERE status = 1 AND featured = 1 ORDER BY sort_order ASC")
        instructors = [dict(r) for r in cur.fetchall()]
        cur.execute("SELECT * FROM galleries WHERE status = 1 ORDER BY sort_order ASC LIMIT 6")
        galleries = [dict(r) for r in cur.fetchall()]
    ctx = _revd_ctx(
        request,
        active_nav="home",
        instructors=instructors,
        galleries=galleries,
        memberships=load_memberships(),
        meta_title="St. Pete Brazilian Jiu-Jitsu | BJJ Classes in St. Petersburg, FL (Rev D)",
    )
    return templates.TemplateResponse(request, "revd/home.html", ctx)


@router.get("/schedule", response_class=HTMLResponse)
@router.get("/schedule/", response_class=HTMLResponse)
async def revd_schedule(request: Request):
    ctx = _revd_ctx(
        request,
        active_nav="schedule",
        meta_title="BJJ Class Schedule | St. Pete Brazilian Jiu-Jitsu",
    )
    return templates.TemplateResponse(request, "revd/schedule.html", ctx)


@router.get("/memberships", response_class=HTMLResponse)
@router.get("/memberships/", response_class=HTMLResponse)
async def revd_memberships(request: Request):
    ctx = _revd_ctx(
        request,
        active_nav="memberships",
        memberships=load_memberships(),
        meta_title="Memberships & Rates | St. Pete Brazilian Jiu-Jitsu",
    )
    return templates.TemplateResponse(request, "revd/memberships.html", ctx)


@router.get("/free-class", response_class=HTMLResponse)
@router.get("/free-class/", response_class=HTMLResponse)
async def revd_free_class(request: Request):
    ctx = _revd_ctx(
        request,
        active_nav="train",
        meta_title="Book Your Free Intro Class | St. Pete Brazilian Jiu-Jitsu",
    )
    return templates.TemplateResponse(request, "revd/free_class.html", ctx)


@router.get("/fundamentals", response_class=HTMLResponse)
@router.get("/fundamentals/", response_class=HTMLResponse)
@router.get("/advanced", response_class=HTMLResponse)
@router.get("/advanced/", response_class=HTMLResponse)
async def revd_program(request: Request):
    is_adv = "/advanced" in request.url.path
    slug = "advanced-classes" if is_adv else "fundamentals-classes"
    with db_cursor() as cur:
        cur.execute("SELECT * FROM programs WHERE slug = ? AND status = 1", (slug,))
        row = cur.fetchone()
    ctx = _revd_ctx(
        request,
        active_nav="train",
        program=dict(row) if row else {"slug": slug, "name": "Advanced Classes" if is_adv else "Fundamentals Classes", "short_desc": "", "description": ""},
        meta_title=f"{'Advanced Classes' if is_adv else 'Fundamentals Classes'} | St. Pete Brazilian Jiu-Jitsu",
    )
    return templates.TemplateResponse(request, "revd/program.html", ctx)


@router.get("/instructors", response_class=HTMLResponse)
@router.get("/instructors/", response_class=HTMLResponse)
async def revd_instructors(request: Request):
    with db_cursor() as cur:
        cur.execute("SELECT * FROM instructors WHERE status = 1 AND featured = 1 ORDER BY sort_order ASC")
        instructors = [dict(r) for r in cur.fetchall()]
    ctx = _revd_ctx(
        request,
        active_nav="academy",
        instructors=instructors,
        meta_title="Instructors | St. Pete Brazilian Jiu-Jitsu",
    )
    return templates.TemplateResponse(request, "revd/instructors.html", ctx)


@router.get("/instructors/{slug}", response_class=HTMLResponse)
async def revd_instructor_detail(request: Request, slug: str):
    if slug == "professor-eduardo-veio-de-lima":
        return RedirectResponse(url="/rev-d/lineage", status_code=302)
    with db_cursor() as cur:
        cur.execute("SELECT * FROM instructors WHERE slug = ? AND status = 1", (slug,))
        row = cur.fetchone()
    if not row:
        return RedirectResponse(url="/rev-d/instructors", status_code=302)
    inst = dict(row)
    ctx = _revd_ctx(
        request,
        active_nav="academy",
        instructor=inst,
        meta_title=f"{inst['name']} | St. Pete Brazilian Jiu-Jitsu",
    )
    return templates.TemplateResponse(request, "revd/instructor_detail.html", ctx)


@router.get("/lineage", response_class=HTMLResponse)
@router.get("/lineage/", response_class=HTMLResponse)
async def revd_lineage(request: Request):
    with db_cursor() as cur:
        cur.execute("SELECT * FROM lineage_entries WHERE status = 1 ORDER BY sort_order ASC, id ASC")
        lineage_entries = [dict(r) for r in cur.fetchall()]
    ctx = _revd_ctx(
        request,
        active_nav="academy",
        lineage_entries=lineage_entries,
        meta_title="Our BJJ Lineage | St. Pete Brazilian Jiu-Jitsu",
    )
    return templates.TemplateResponse(request, "revd/lineage.html", ctx)


@router.get("/photos", response_class=HTMLResponse)
@router.get("/photos/", response_class=HTMLResponse)
async def revd_photos(request: Request):
    with db_cursor() as cur:
        cur.execute("SELECT * FROM galleries WHERE status = 1 ORDER BY sort_order ASC")
        galleries = [dict(r) for r in cur.fetchall()]
        cur.execute("SELECT id FROM gallery_photos")
        all_photos = cur.fetchall()
    ctx = _revd_ctx(
        request,
        active_nav="academy",
        galleries=galleries,
        all_photos=all_photos,
        meta_title="Photo Galleries | St. Pete Brazilian Jiu-Jitsu",
    )
    return templates.TemplateResponse(request, "revd/photos.html", ctx)


@router.get("/photos/{slug}", response_class=HTMLResponse)
async def revd_gallery_detail(request: Request, slug: str):
    with db_cursor() as cur:
        cur.execute("SELECT * FROM galleries WHERE slug = ? AND status = 1", (slug,))
        row = cur.fetchone()
        if not row:
            return RedirectResponse(url="/rev-d/photos", status_code=302)
        gallery = dict(row)
        cur.execute("SELECT * FROM gallery_photos WHERE gallery_id = ? ORDER BY sort_order ASC", (gallery["id"],))
        photos = [dict(r) for r in cur.fetchall()]
    ctx = _revd_ctx(
        request,
        active_nav="academy",
        gallery=gallery,
        photos=photos,
        meta_title=f"{gallery['title']} — Photos | St. Pete Brazilian Jiu-Jitsu",
    )
    return templates.TemplateResponse(request, "revd/gallery_detail.html", ctx)


@router.get("/news", response_class=HTMLResponse)
@router.get("/news/", response_class=HTMLResponse)
async def revd_news(request: Request):
    with db_cursor() as cur:
        cur.execute("SELECT * FROM posts WHERE status = 1 ORDER BY published_at DESC")
        posts = [dict(r) for r in cur.fetchall()]
    ctx = _revd_ctx(
        request,
        active_nav="academy",
        posts=posts,
        meta_title="Mat Corner — Academy News & Promotions | St. Pete BJJ",
    )
    return templates.TemplateResponse(request, "revd/news.html", ctx)


@router.get("/news/{slug}", response_class=HTMLResponse)
async def revd_post_detail(request: Request, slug: str):
    with db_cursor() as cur:
        cur.execute("SELECT * FROM posts WHERE slug = ? AND status = 1", (slug,))
        row = cur.fetchone()
    if not row:
        return RedirectResponse(url="/rev-d/news", status_code=302)
    post = dict(row)
    ctx = _revd_ctx(
        request,
        active_nav="academy",
        post=post,
        meta_title=f"{post['title']} | St. Pete Brazilian Jiu-Jitsu",
    )
    return templates.TemplateResponse(request, "revd/post_detail.html", ctx)


@router.get("/faq", response_class=HTMLResponse)
@router.get("/faq/", response_class=HTMLResponse)
async def revd_faq(request: Request):
    ctx = _revd_ctx(
        request,
        active_nav="academy",
        meta_title="Frequently Asked Questions | St. Pete Brazilian Jiu-Jitsu",
    )
    return templates.TemplateResponse(request, "revd/faq.html", ctx)


@router.get("/contact", response_class=HTMLResponse)
@router.get("/contact/", response_class=HTMLResponse)
async def revd_contact(request: Request):
    ctx = _revd_ctx(
        request,
        active_nav="contact",
        meta_title="Contact Us | St. Pete Brazilian Jiu-Jitsu",
    )
    return templates.TemplateResponse(request, "revd/contact.html", ctx)
