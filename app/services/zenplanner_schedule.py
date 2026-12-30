"""Live ZenPlanner Calendar Fetcher & Parser (Zero-Dependency Stdlib HTMLParser).

Pulls Sean's live class schedule directly from ZenPlanner's server-rendered list view
(https://stpetebjj.sites.zenplanner.com/calendar.cfm?VIEW=list&DATE=YYYY-MM-DD),
caches each week for 15 minutes in memory, and returns clean structured day/class
records for fast, responsive rendering on both desktop and mobile.
"""

from __future__ import annotations

import re
import time
import urllib.request
from datetime import datetime, timedelta
from html.parser import HTMLParser
from zoneinfo import ZoneInfo

EST_TZ = ZoneInfo("America/New_York")
ZP_CALENDAR_URL = "https://stpetebjj.sites.zenplanner.com/calendar.cfm"
CACHE_TTL_SECONDS = 900  # 15 minutes
_CACHE: dict[str, tuple[float, list[dict]]] = {}


class _ZPCalendarListParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.in_calendar_table = False
        self.table_depth = 0
        self.in_tr = False
        self.tr_class = ""
        self.in_cell = False
        self.cell_buf: list[str] = []
        self.current_row: list[str] = []
        self.rows: list[tuple[str, list[str]]] = []

    def handle_starttag(self, tag, attrs):
        attrs_dict = dict(attrs)
        cls = attrs_dict.get("class", "")
        if tag == "table":
            if not self.in_calendar_table and "calendar" in cls.split():
                self.in_calendar_table = True
                self.table_depth = 1
            elif self.in_calendar_table:
                self.table_depth += 1
        elif self.in_calendar_table and self.table_depth == 1:
            if tag == "tr":
                self.in_tr = True
                self.tr_class = cls
                self.current_row = []
            elif tag in ("td", "th") and self.in_tr:
                self.in_cell = True
                self.cell_buf = []

    def handle_endtag(self, tag):
        if tag == "table" and self.in_calendar_table:
            self.table_depth -= 1
            if self.table_depth <= 0:
                self.in_calendar_table = False
        elif self.in_calendar_table and self.table_depth == 1:
            if tag in ("td", "th") and self.in_cell:
                text = " ".join("".join(self.cell_buf).split())
                self.current_row.append(text)
                self.in_cell = False
            elif tag == "tr" and self.in_tr:
                if self.current_row:
                    self.rows.append((self.tr_class, self.current_row))
                self.in_tr = False

    def handle_data(self, data):
        if self.in_cell:
            self.cell_buf.append(data)


def _classify_session(title: str) -> tuple[str, str]:
    t = title.lower()
    if "fundamental" in t or "white belt" in t:
        return "fundamentals", "Fundamentals"
    if "advanced" in t:
        return "advanced", "Advanced"
    if "takedown" in t or "judo" in t:
        return "takedowns", "Takedowns"
    if "open mat" in t or "funday" in t or "study hall" in t:
        return "open-mat", "Open Mat"
    return "all-levels", "All Levels"


def _clean_title(raw: str) -> tuple[str, bool]:
    canceled = "canceled" in raw.lower() or "cancelled" in raw.lower()
    cleaned = re.sub(r"(?i)cancell?ed:\s*", "", raw).strip()
    cleaned = re.sub(r"\s*\(\d+/\d+\)\s*$", "", cleaned).strip()
    return cleaned, canceled


def fetch_week_schedule(week_offset: int = 0) -> dict:
    """Fetch 7 days of live classes from ZenPlanner starting today (or offset by weeks)."""
    week_offset = max(-1, min(week_offset, 4))
    today_est = datetime.now(EST_TZ).date()
    target_date = today_est + timedelta(days=week_offset * 7)
    date_str = target_date.strftime("%Y-%m-%d")

    now_ts = time.time()
    cached = _CACHE.get(date_str)
    if cached and (now_ts - cached[0]) < CACHE_TTL_SECONDS:
        days = cached[1]
        return {
            "days": days,
            "week_offset": week_offset,
            "date_str": date_str,
            "live_ok": len(days) > 0,
        }

    days: list[dict] = []
    try:
        url = f"{ZP_CALENDAR_URL}?VIEW=list&DATE={date_str}"
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0 Safari/537.36"
            },
        )
        html = urllib.request.urlopen(req, timeout=10).read().decode("utf-8", "ignore")
        parser = _ZPCalendarListParser()
        parser.feed(html)

        current_day: dict | None = None
        for tr_class, cells in parser.rows:
            cls_tokens = tr_class.split()
            if "group" in cls_tokens and cells:
                day_label = cells[0].strip()
                if day_label:
                    current_day = {"date_label": day_label, "sessions": []}
                    days.append(current_day)
            elif "item" in cls_tokens and current_day is not None and len(cells) >= 2:
                time_str = cells[0].strip()
                raw_title = cells[1].strip()
                instructor = cells[2].strip() if len(cells) >= 3 else ""
                if instructor.lower() in ("main location", ""):
                    instructor = ""
                title, canceled = _clean_title(raw_title)
                if not title:
                    continue
                cat_slug, cat_label = _classify_session(title)
                is_nogi = "no gi" in title.lower() or "no-gi" in title.lower()
                current_day["sessions"].append({
                    "time": time_str,
                    "title": title,
                    "instructor": instructor,
                    "category": cat_slug,
                    "category_label": cat_label,
                    "is_nogi": is_nogi,
                    "is_beginner_friendly": cat_slug in ("fundamentals", "all-levels"),
                    "canceled": canceled,
                })

        # Keep up to 7 upcoming days cleanly
        days = [d for d in days if d["sessions"]][:7]
        if days:
            _CACHE[date_str] = (now_ts, days)
    except Exception:
        # If cached stale data exists, serve it cleanly rather than failing
        if cached:
            days = cached[1]

    return {
        "days": days,
        "week_offset": week_offset,
        "date_str": date_str,
        "live_ok": len(days) > 0,
    }
