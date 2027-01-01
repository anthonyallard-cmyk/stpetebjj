import re
from datetime import datetime
from zoneinfo import ZoneInfo
from fastapi import APIRouter, Request, Query
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from pathlib import Path
from app.config import settings, TEMPLATES_DIR, STATIC_DIR
from app.database import db_cursor
from app.routers.frontend import get_common_context, load_memberships
from app.services.zenplanner_schedule import fetch_week_schedule

_P = "" if settings.REVE_ROOT_MODE else "/rev-e"
router = APIRouter(prefix=_P)
january_router = APIRouter()
root_legacy_router = APIRouter()
templates = Jinja2Templates(directory=str(TEMPLATES_DIR))

_OPT_IMAGE_MAP = {
    "/wp-content/uploads/2019/05/Slide2web.jpg": "/static/images/opt/Slide2web.webp",
    "/wp-content/uploads/2016/12/seangregrichweb.jpg": "/static/images/opt/seangregrichweb.webp",
    "/wp-content/uploads/2019/05/Slide-1.jpg": "/static/images/opt/Slide-1.webp",
    "/wp-content/uploads/2016/11/scrambleweb.jpg": "/static/images/opt/scrambleweb.webp",
    "/wp-content/uploads/2016/11/guardpassweb.jpg": "/static/images/opt/guardpassweb.webp",
    "/wp-content/uploads/2016/11/classphotoweb.jpg": "/static/images/opt/classphotoweb.webp",
    "/wp-content/uploads/2019/02/BJJ_Promotions_2019-65.jpg": "/static/images/opt/BJJ_Promotions_2019-65.webp",
    "/wp-content/uploads/2016/11/armbarweb.jpg": "/static/images/opt/armbarweb.webp",
    "/wp-content/uploads/2016/11/scissorsweepweb.jpg": "/static/images/opt/scissorsweepweb.webp",
    "/wp-content/uploads/2019/05/AJ1web.jpg": "/static/images/opt/AJ1web.webp",
    "/wp-content/uploads/2015/09/1532000_636794079699663_806380614_n.jpg": "/static/images/opt/judo-takedowns.webp",
    "/wp-content/uploads/2015/11/seanweb.jpg": "/static/images/opt/seanweb.webp",
    "/wp-content/uploads/2025/03/Danny2.jpg": "/static/images/opt/Danny2.webp",
    "/wp-content/uploads/2015/11/SHANE-web.jpg": "/static/images/opt/SHANE-web.webp",
    "/wp-content/uploads/2023/02/brianweb.webp": "/static/images/opt/brianweb.webp",
    "/wp-content/uploads/2023/02/JR3.webp": "/static/images/opt/JR3.webp",
    "/wp-content/uploads/2025/03/jOutlaw.jpg": "/static/images/opt/jOutlaw.webp",
    "/wp-content/uploads/2015/11/rodrigoweb.jpg": "/static/images/opt/rodrigoweb.webp",
}


def opt_img(url: str) -> str:
    """Return optimized WebP path when available on disk, falling back safely to original URL."""
    clean = (url or "").split("?", 1)[0]
    mapped = _OPT_IMAGE_MAP.get(clean)
    if mapped and (STATIC_DIR / mapped[len("/static/"):]).exists():
        return mapped
    return url or ""


templates.env.globals["opt_img"] = opt_img

JANUARY_PROMO_ZENPLANNER_URL = (
    "https://stpetebjj.sites.zenplanner.com/membershipTemplate-view.cfm"
    "?membershipTemplateId=04A4898E-EFDD-4659-B14B-5A9EEE1A96DE"
)
EST_TZ = ZoneInfo("America/New_York")
JANUARY_PROMO_END_EST = datetime(2027, 2, 1, 0, 0, 0, tzinfo=EST_TZ)


def is_january_promo_active() -> bool:
    """Active through Jan 31, 2027 11:59:59 PM EST; auto-hides Feb 1, 2027 00:00 EST."""
    return datetime.now(EST_TZ) < JANUARY_PROMO_END_EST

REVE_FAQS = [
    {
        "question": "Do I need to be in shape before starting?",
        "answer": "No. You can begin at your current fitness level and progress at your own pace. Our Fundamentals classes are designed to help you learn in a supportive environment.",
    },
    {
        "question": "What should I expect for my first class?",
        "answer": "Your first class is free, with no obligation to join. No experience or equipment is necessary. Choose a Fundamentals class (we recommend Gi Fundamentals for beginners), complete your registration and waiver online, and arrive 10 minutes early so we can fit you with a clean loaner gi and introduce you to your training partner.",
    },
    {
        "question": "What do/can I wear to class?",
        "answer": "For your free introductory class, simply wear a comfortable t-shirt and athletic shorts or sweatpants (no zippers or pockets if possible). We will provide a clean loaner gi (uniform) for you to borrow at no charge.",
    },
    {
        "question": "What ages do you teach?",
        "answer": "We welcome students ages 12 and older in our regular Fundamentals classes. We do not offer a separate children's program.",
    },
    {
        "question": "How much does it cost?",
        "answer": "Our Unlimited Monthly membership is $130/month, Unlimited Juniors (ages 12–18) is $110/month, 6 Months Unlimited is $700, a 10-Class Package is $180, and single drop-ins are $20. Our regular memberships are billed month to month, with no long-term commitment. We require 15 days’ notice to cancel. Your first class is always free, so come train with us and see if the academy is right for you.",
    },
    {
        "question": "Are visitors welcome?",
        "answer": "Absolutely. We welcome visiting students from all academies and affiliations. Our single-class drop-in rate is $20, and we recognize BJJ Globetrotters members.",
    },
    {
        "question": "How do I know if jiu-jitsu is right for me?",
        "answer": "Come try a free first class with us — there is no obligation to join. Jiu-jitsu is a workout with a purpose that builds fitness, confidence, and practical skills alongside welcoming training partners.",
    },
]

FEATURED_MAT_PHOTOS = [
    {"src": "/wp-content/uploads/2019/05/Slide2web.jpg", "caption": "The St. Pete BJJ team on the blue mats"},
    {"src": "/wp-content/uploads/2019/05/Slide-1.jpg", "caption": "Coach Sean Lynch leading a Fundamentals class"},
    {"src": "/wp-content/uploads/2016/11/scrambleweb.jpg", "caption": "Live gi sparring in front of the St. Pete BJJ wall crest"},
    {"src": "/wp-content/uploads/2016/11/guardpassweb.jpg", "caption": "Technical guard passing during Advanced training"},
    {"src": "/wp-content/uploads/2019/02/BJJ_Promotions_2019-65.jpg", "caption": "Belt promotions and academy celebration"},
    {"src": "/wp-content/uploads/2016/12/seangregrichweb.jpg", "caption": "Guest black belt seminars and lifelong friendships"},
    {"src": "/wp-content/uploads/2016/11/classphotoweb.jpg", "caption": "Evening class crew on Haines Rd N"},
    {"src": "/wp-content/uploads/2016/11/armbarweb.jpg", "caption": "Submission drilling and live positional rounds"},
    {"src": "/wp-content/uploads/2019/05/AJ1web.jpg", "caption": "Special guest seminar instruction on our mats"},
]

INSTAGRAM_PREVIEW_PHOTOS = [
    {"src": "/wp-content/uploads/2019/05/Slide2web.jpg", "caption": "St. Pete BJJ team photo"},
    {"src": "/wp-content/uploads/2016/11/scissorsweepweb.jpg", "caption": "Gi fundamentals technique"},
    {"src": "/wp-content/uploads/2019/02/BJJ_Promotions_2019-65.jpg", "caption": "Belt promotions"},
    {"src": "/wp-content/uploads/2016/11/scrambleweb.jpg", "caption": "Live sparring"},
    {"src": "/wp-content/uploads/2016/12/seangregrichweb.jpg", "caption": "Black belt coaches"},
    {"src": "/wp-content/uploads/2016/11/classphotoweb.jpg", "caption": "Training community"},
]


def _clean_copy_for_reve(text: str) -> str:
    if not text:
        return ""
    cleaned = re.sub(r"16-week", "12-week", text, flags=re.IGNORECASE)
    cleaned = re.sub(r"with zero long-term contracts\.?", "with no long-term commitment (15 days’ notice to cancel).", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"no long-term contract required", "no long-term commitment (15 days’ notice to cancel)", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"no contract required", "no long-term commitment (15 days’ notice to cancel)", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"no contracts", "no long-term commitment", cleaned, flags=re.IGNORECASE)
    return cleaned


def _load_reve_memberships() -> list[dict]:
    rows = load_memberships()
    cleaned_rows = []
    for m in rows:
        item = dict(m)
        item["clean_description"] = _clean_copy_for_reve(item.get("description", ""))
        item["clean_features"] = [_clean_copy_for_reve(f) for f in (item.get("features") or [])]
        cleaned_rows.append(item)
    return cleaned_rows


def _reve_ctx(request: Request, active_nav: str = "", rev_prefix: str | None = None, show_switcher: bool | None = None, **extra) -> dict:
    ctx = get_common_context(request)
    site = ctx["site"]
    jan_url = (site.get("january_special_url") or "").strip() or JANUARY_PROMO_ZENPLANNER_URL
    eff_prefix = _P if rev_prefix is None else rev_prefix
    eff_switcher = (not settings.REVE_ROOT_MODE) if show_switcher is None else show_switcher
    ctx.update({
        "rev_prefix": eff_prefix,
        "active_nav": active_nav,
        "show_preview_switcher": eff_switcher,
        "reve_faqs": REVE_FAQS,
        "january_promo_url": jan_url,
        "january_promo_active": is_january_promo_active(),
        **extra,
    })
    return ctx


async def reve_home(request: Request):
    with db_cursor() as cur:
        cur.execute("SELECT * FROM instructors WHERE status = 1 AND featured = 1 ORDER BY sort_order ASC")
        instructors = [dict(r) for r in cur.fetchall()]
    ctx = _reve_ctx(
        request,
        active_nav="home",
        instructors=instructors,
        memberships=_load_reve_memberships(),
        meta_title="St. Pete Brazilian Jiu-Jitsu | BJJ Classes in St. Petersburg, FL",
        meta_description="Brazilian Jiu-Jitsu in St. Petersburg, Florida. Train Gi, No-Gi, and Judo takedowns with experienced black belt coaches. Month-to-month memberships and your first class is free.",
        og_image="/static/images/opt/Slide2web.webp",
    )
    return templates.TemplateResponse(request, "reve/home.html", ctx)


if settings.REVE_ROOT_MODE:
    router.add_api_route("/", reve_home, methods=["GET"], response_class=HTMLResponse)
else:
    router.add_api_route("", reve_home, methods=["GET"], response_class=HTMLResponse)
    router.add_api_route("/", reve_home, methods=["GET"], response_class=HTMLResponse)


JANUARY_EXPIRED_REDIRECT_URL = f"{_P}/memberships"


@router.get("/january-special", response_class=HTMLResponse)
@router.get("/january-special/", response_class=HTMLResponse)
async def reve_january_special(request: Request):
    if not is_january_promo_active():
        return RedirectResponse(url=f"{_P}/memberships", status_code=302)
    ctx = _reve_ctx(
        request,
        active_nav="train",
        meta_title="Start Your Jiu-Jitsu Journey This January — 2 Months + Free Gi for $199 | St. Pete BJJ",
        meta_description="Two months of Fundamentals Brazilian Jiu-Jitsu + a free gi for just $199. Designed for brand-new beginners. Available January 1–31, 2027 at St. Pete BJJ.",
    )
    return templates.TemplateResponse(request, "reve/january_special.html", ctx)


@january_router.get("/january-special", response_class=HTMLResponse)
@january_router.get("/january-special/", response_class=HTMLResponse)
async def root_january_special(request: Request):
    """Campaign-ready standalone landing page URL for January 1 launch.
    Automatically redirects to the regular memberships page after Jan 31, 2027 EST.
    """
    if not is_january_promo_active():
        return RedirectResponse(url=JANUARY_EXPIRED_REDIRECT_URL, status_code=302)
    ctx = _reve_ctx(
        request,
        active_nav="train",
        rev_prefix="/rev-e",
        show_switcher=False,
        meta_title="Start Your Jiu-Jitsu Journey This January — 2 Months + Free Gi for $199 | St. Pete BJJ",
        meta_description="Two months of Fundamentals Brazilian Jiu-Jitsu + a free gi for just $199. Designed for brand-new beginners. Available January 1–31, 2027 at St. Pete BJJ.",
    )
    return templates.TemplateResponse(request, "reve/january_special.html", ctx)


@router.get("/schedule", response_class=HTMLResponse)
@router.get("/schedule/", response_class=HTMLResponse)
async def reve_schedule(request: Request, week: int = Query(0, ge=-1, le=4)):
    schedule_data = fetch_week_schedule(week_offset=week)
    ctx = _reve_ctx(
        request,
        active_nav="schedule",
        schedule=schedule_data,
        meta_title="BJJ Class Schedule | St. Pete Brazilian Jiu-Jitsu",
        meta_description="Live weekly Brazilian Jiu-Jitsu class schedule in St. Petersburg, FL — Gi Fundamentals, Advanced BJJ, No-Gi grappling, Judo takedowns, and Open Mat. Your first class is free.",
    )
    return templates.TemplateResponse(request, "reve/schedule.html", ctx)


@router.get("/brazilian-jiu-jitsu-class-schedule-saint-petersburg-florida-2")
@router.get("/upcoming-schedule")
async def reve_legacy_schedule_redirect():
    return RedirectResponse(url=f"{_P}/schedule", status_code=301)


@router.get("/fundamentals-classes")
async def reve_legacy_fundamentals_redirect():
    return RedirectResponse(url=f"{_P}/fundamentals", status_code=301)


@router.get("/advanced-classes")
async def reve_legacy_advanced_redirect():
    return RedirectResponse(url=f"{_P}/advanced", status_code=301)


@router.get("/membership")
async def reve_legacy_membership_redirect():
    return RedirectResponse(url=f"{_P}/memberships", status_code=301)


@router.get("/st-pete-jiu-jitsu-professors")
@router.get("/staff")
@router.get("/professors")
@router.get("/dt_team")
@router.get("/dt_team_category/{cat_slug}")
async def reve_legacy_instructors_redirect(cat_slug: str = ""):
    return RedirectResponse(url=f"{_P}/instructors", status_code=301)


@router.get("/dt_team/professor-eduardo-veio-de-lima")
async def reve_legacy_lineage_redirect():
    return RedirectResponse(url=f"{_P}/lineage", status_code=301)


@router.get("/dt_team/{slug}")
async def reve_legacy_team_member_redirect(slug: str):
    if slug == "professor-eduardo-veio-de-lima":
        return RedirectResponse(url=f"{_P}/lineage", status_code=301)
    return RedirectResponse(url=f"{_P}/instructors/{slug}", status_code=301)


@router.get("/st-pete-bjj-photo-galleries")
@router.get("/dt_gallery")
@router.get("/dt_gallery/{slug}")
@router.get("/dt_gallery_category/{cat_slug}")
async def reve_legacy_galleries_redirect(slug: str = "", cat_slug: str = ""):
    return RedirectResponse(url=f"{_P}/life-on-the-mats", status_code=301)


@router.get("/qa")
async def reve_legacy_faq_redirect():
    return RedirectResponse(url=f"{_P}/faq", status_code=301)


@router.get("/news")
async def reve_legacy_news_redirect():
    return RedirectResponse(url=_P or "/", status_code=301)


@router.get("/free-trial")
async def reve_legacy_freetrial_redirect():
    return RedirectResponse(url=f"{_P}/free-class", status_code=301)


@router.get("/new-year-special")
async def reve_legacy_newyear_redirect():
    target = f"{_P}/january-special" if is_january_promo_active() else f"{_P}/memberships"
    return RedirectResponse(url=target, status_code=302)


@router.get("/memberships", response_class=HTMLResponse)
@router.get("/memberships/", response_class=HTMLResponse)
async def reve_memberships(request: Request):
    ctx = _reve_ctx(
        request,
        active_nav="memberships",
        memberships=_load_reve_memberships(),
        meta_title="Memberships & Rates | St. Pete Brazilian Jiu-Jitsu",
        meta_description="Transparent month-to-month BJJ membership rates in St. Petersburg, FL ($130/mo Unlimited, $110/mo Juniors, $20 Drop-In) with no long-term commitment and 15 days' notice to cancel.",
    )
    return templates.TemplateResponse(request, "reve/memberships.html", ctx)


@router.get("/free-class", response_class=HTMLResponse)
@router.get("/free-class/", response_class=HTMLResponse)
async def reve_free_class(request: Request):
    ctx = _reve_ctx(
        request,
        active_nav="train",
        meta_title="Book Your Free First Class | St. Pete Brazilian Jiu-Jitsu",
        meta_description="Book your free first Brazilian Jiu-Jitsu class in St. Petersburg, FL. No experience or equipment needed — clean loaner gi provided. Register and sign your waiver online.",
    )
    return templates.TemplateResponse(request, "reve/free_class.html", ctx)


@router.get("/fundamentals", response_class=HTMLResponse)
@router.get("/fundamentals/", response_class=HTMLResponse)
async def reve_fundamentals(request: Request):
    ctx = _reve_ctx(
        request,
        active_nav="train",
        meta_title="Fundamentals Classes (12-Week Curriculum) | St. Pete Brazilian Jiu-Jitsu",
        meta_description="Our 12-week Brazilian Jiu-Jitsu Fundamentals curriculum in St. Petersburg, FL introduces essential grappling positions, escapes, sweeps, and submissions for beginners.",
    )
    return templates.TemplateResponse(request, "reve/fundamentals.html", ctx)


@router.get("/advanced", response_class=HTMLResponse)
@router.get("/advanced/", response_class=HTMLResponse)
async def reve_advanced(request: Request):
    ctx = _reve_ctx(
        request,
        active_nav="train",
        meta_title="Advanced Classes | St. Pete Brazilian Jiu-Jitsu",
        meta_description="Advanced Brazilian Jiu-Jitsu classes in St. Petersburg, FL for students with three stripes on their white belt or higher — deeper technical exploration and live training.",
    )
    return templates.TemplateResponse(request, "reve/advanced.html", ctx)


@router.get("/instructors", response_class=HTMLResponse)
@router.get("/instructors/", response_class=HTMLResponse)
async def reve_instructors(request: Request):
    with db_cursor() as cur:
        cur.execute("SELECT * FROM instructors WHERE status = 1 AND featured = 1 ORDER BY sort_order ASC")
        instructors = [dict(r) for r in cur.fetchall()]
    ctx = _reve_ctx(
        request,
        active_nav="academy",
        instructors=instructors,
        meta_title="Instructors | St. Pete Brazilian Jiu-Jitsu",
        meta_description="Meet the experienced Brazilian Jiu-Jitsu, judo, and wrestling coaches at St. Pete BJJ in St. Petersburg, FL led by 4th Degree Black Belt Coach Sean Lynch.",
    )
    return templates.TemplateResponse(request, "reve/instructors.html", ctx)


@router.get("/instructors/{slug}", response_class=HTMLResponse)
async def reve_instructor_detail(request: Request, slug: str):
    if slug == "professor-eduardo-veio-de-lima":
        return RedirectResponse(url=f"{_P}/lineage", status_code=302)
    with db_cursor() as cur:
        cur.execute("SELECT * FROM instructors WHERE slug = ? AND status = 1", (slug,))
        row = cur.fetchone()
    if not row:
        return RedirectResponse(url=f"{_P}/instructors", status_code=302)
    inst = dict(row)
    ctx = _reve_ctx(
        request,
        active_nav="academy",
        instructor=inst,
        meta_title=f"{inst['name']} | St. Pete Brazilian Jiu-Jitsu",
        meta_description=f"Meet {inst['name']} ({inst.get('rank', 'Black Belt')}) at St. Pete Brazilian Jiu-Jitsu in St. Petersburg, FL.",
        og_image=opt_img(inst.get("image", "")),
    )
    return templates.TemplateResponse(request, "reve/instructor_detail.html", ctx)


@router.get("/lineage", response_class=HTMLResponse)
@router.get("/lineage/", response_class=HTMLResponse)
async def reve_lineage(request: Request):
    with db_cursor() as cur:
        cur.execute("SELECT * FROM lineage_entries WHERE status = 1 ORDER BY sort_order ASC, id ASC")
        lineage_entries = [dict(r) for r in cur.fetchall()]
    ctx = _reve_ctx(
        request,
        active_nav="academy",
        lineage_entries=lineage_entries,
        meta_title="Our BJJ Lineage | St. Pete Brazilian Jiu-Jitsu",
        meta_description='Direct Brazilian Jiu-Jitsu lineage at St. Pete BJJ: Mitsuyo Maeda, Carlos Gracie, Carlos Gracie Jr., Professor Eduardo "Veio" de Lima, and Coach Sean Lynch.',
    )
    return templates.TemplateResponse(request, "reve/lineage.html", ctx)


@router.get("/life-on-the-mats", response_class=HTMLResponse)
@router.get("/life-on-the-mats/", response_class=HTMLResponse)
async def reve_life_on_the_mats(request: Request):
    ctx = _reve_ctx(
        request,
        active_nav="academy",
        featured_photos=FEATURED_MAT_PHOTOS,
        instagram_preview_photos=INSTAGRAM_PREVIEW_PHOTOS,
        meta_title="Life on the Mats | St. Pete Brazilian Jiu-Jitsu",
        meta_description="Get a glimpse of everyday life at St. Pete BJJ, from classes and training sessions to seminars, promotions and time spent together on the mats.",
    )
    return templates.TemplateResponse(request, "reve/life_on_the_mats.html", ctx)


@router.get("/photos", response_class=HTMLResponse)
@router.get("/photos/", response_class=HTMLResponse)
@router.get("/photos/{slug}", response_class=HTMLResponse)
async def reve_photos_redirect(request: Request, slug: str = ""):
    return RedirectResponse(url=f"{_P}/life-on-the-mats", status_code=301)


@router.get("/faq", response_class=HTMLResponse)
@router.get("/faq/", response_class=HTMLResponse)
async def reve_faq(request: Request):
    ctx = _reve_ctx(
        request,
        active_nav="academy",
        meta_title="Frequently Asked Questions | St. Pete Brazilian Jiu-Jitsu",
        meta_description="Answers to common questions about starting Brazilian Jiu-Jitsu at St. Pete BJJ: fitness level, ages 12+, free loaner gi, pricing, and visiting grapplers.",
    )
    return templates.TemplateResponse(request, "reve/faq.html", ctx)


@router.get("/contact", response_class=HTMLResponse)
@router.get("/contact/", response_class=HTMLResponse)
async def reve_contact(request: Request):
    ctx = _reve_ctx(
        request,
        active_nav="contact",
        meta_title="Contact Us | St. Pete Brazilian Jiu-Jitsu",
        meta_description="Contact St. Pete Brazilian Jiu-Jitsu at 5540 Haines Rd N, St. Petersburg, FL 33714. Text (preferred) or call (727) 619-4255, or send us a message online.",
    )
    return templates.TemplateResponse(request, "reve/contact.html", ctx)


# =====================================================================
# ROOT PRODUCTION LEGACY REDIRECTS & 404 (ACTIVE WHEN REVE_ROOT_MODE=true)
# =====================================================================

@root_legacy_router.get("/rev-e")
@root_legacy_router.get("/rev-e/{rest:path}")
async def root_strip_reve_prefix(rest: str = ""):
    clean = "/" + rest.lstrip("/") if rest else "/"
    return RedirectResponse(url=clean, status_code=301)


@root_legacy_router.get("/category/{cat_slug}")
@root_legacy_router.get("/tag/{tag_slug}")
@root_legacy_router.get("/author/{author_slug}")
@root_legacy_router.get("/{year:int}/{month:int}")
async def root_legacy_archives_redirect():
    return RedirectResponse(url="/", status_code=301)


@root_legacy_router.get("/sitemap")
async def root_sitemap_redirect():
    return RedirectResponse(url="/sitemap.xml", status_code=301)


@root_legacy_router.get("/{slug}", response_class=HTMLResponse)
async def root_legacy_post_or_404(request: Request, slug: str):
    with db_cursor() as cur:
        cur.execute("SELECT slug FROM posts WHERE slug = ? AND status = 1", (slug,))
        if cur.fetchone():
            return RedirectResponse(url="/", status_code=301)
        cur.execute("SELECT slug FROM galleries WHERE slug = ? AND status = 1", (slug,))
        if cur.fetchone():
            return RedirectResponse(url="/life-on-the-mats", status_code=301)
        cur.execute("SELECT slug FROM instructors WHERE slug = ? AND status = 1", (slug,))
        if cur.fetchone():
            return RedirectResponse(url=f"/instructors/{slug}", status_code=301)

    ctx = _reve_ctx(
        request,
        active_nav="",
        meta_title="Page Not Found | St. Pete Brazilian Jiu-Jitsu",
        meta_description="Explore Brazilian Jiu-Jitsu classes, live schedules, and memberships at St. Pete BJJ in St. Petersburg, FL.",
    )
    return templates.TemplateResponse(request, "reve/404.html", ctx, status_code=404)
