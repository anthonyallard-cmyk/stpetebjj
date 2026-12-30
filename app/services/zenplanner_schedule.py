"""Live ZenPlanner Calendar Fetcher & Parser (Zero-Dependency Stdlib HTMLParser).

ZenPlanner's `calendar.cfm?VIEW=list&DATE=YYYY-MM-DD` returns the ENTIRE month
containing `DATE`. This module caches each fetched month for 15 minutes, parses
each day's real calendar date, and slices strictly to the requested 7-day
Sunday–Saturday week in America/New_York (spanning two months cleanly when a
week crosses a month boundary, e.g., Dec 27, 2026 – Jan 2, 2027).
"""

from __future__ import annotations

import re
import time
import urllib.request
from datetime import date, datetime, timedelta
from html.parser import HTMLParser
from zoneinfo import ZoneInfo

EST_TZ = ZoneInfo("America/New_York")
ZP_CALENDAR_URL = "https://stpetebjj.sites.zenplanner.com/calendar.cfm"
CACHE_TTL_SECONDS = 900  # 15 minutes
_MONTH_CACHE: dict[str, tuple[float, dict[date, dict]]] = {}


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


def _parse_day_label(label: str) -> date | None:
    """Parse ZenPlanner group headers like 'Wednesday, December 30, 2026'."""
    for fmt in ("%A, %B %d, %Y", "%a, %b %d, %Y", "%B %d, %Y"):
        try:
            return datetime.strptime(label.strip(), fmt).date()
        except ValueError:
            continue
    return None


def _fetch_month_days(year: int, month: int) -> dict[date, dict]:
    ym_key = f"{year:04d}-{month:02d}"
    now_ts = time.time()
    cached = _MONTH_CACHE.get(ym_key)
    if cached and (now_ts - cached[0]) < CACHE_TTL_SECONDS:
        return cached[1]

    days_by_date: dict[date, dict] = {}
    try:
        url = f"{ZP_CALENDAR_URL}?VIEW=list&DATE={ym_key}-01"
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0 Safari/537.36"
            },
        )
        html = urllib.request.urlopen(req, timeout=10).read().decode("utf-8", "ignore")
        parser = _ZPCalendarListParser()
        parser.feed(html)

        current_date: date | None = None
        for tr_class, cells in parser.rows:
            cls_tokens = tr_class.split()
            if "group" in cls_tokens and cells:
                day_label = cells[0].strip()
                parsed_d = _parse_day_label(day_label)
                if parsed_d:
                    current_date = parsed_d
                    days_by_date.setdefault(parsed_d, {"date": parsed_d, "date_label": day_label, "sessions": []})
                else:
                    current_date = None
            elif "item" in cls_tokens and current_date is not None and len(cells) >= 2:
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
                days_by_date[current_date]["sessions"].append({
                    "time": time_str,
                    "title": title,
                    "instructor": instructor,
                    "category": cat_slug,
                    "category_label": cat_label,
                    "is_nogi": is_nogi,
                    "is_beginner_friendly": cat_slug in ("fundamentals", "all-levels"),
                    "canceled": canceled,
                })

        if days_by_date:
            _MONTH_CACHE[ym_key] = (now_ts, days_by_date)
    except Exception:
        if cached:
            return cached[1]

    return days_by_date


def _format_range(start_d: date, end_d: date) -> str:
    if start_d.year != end_d.year:
        return f"{start_d.strftime('%b')} {start_d.day}, {start_d.year} – {end_d.strftime('%b')} {end_d.day}, {end_d.year}"
    if start_d.month != end_d.month:
        return f"{start_d.strftime('%b')} {start_d.day} – {end_d.strftime('%b')} {end_d.day}, {end_d.year}"
    return f"{start_d.strftime('%b')} {start_d.day} – {end_d.day}, {end_d.year}"


def fetch_week_schedule(week_offset: int = 0) -> dict:
    """Fetch the exact Sunday–Saturday calendar week in EST (spanning month boundaries cleanly)."""
    week_offset = max(-1, min(week_offset, 4))
    today_est = datetime.now(EST_TZ).date()
    days_since_sunday = (today_est.weekday() + 1) % 7  # Sun=0, Mon=1, ..., Sat=6
    week_start = today_est - timedelta(days=days_since_sunday) + timedelta(days=week_offset * 7)
    week_end = week_start + timedelta(days=6)

    # Fetch 1 or 2 months covered by [week_start, week_end]
    months_needed = {(week_start.year, week_start.month), (week_end.year, week_end.month)}
    merged: dict[date, dict] = {}
    for yr, mo in sorted(months_needed):
        merged.update(_fetch_month_days(yr, mo))

    days: list[dict] = []
    for i in range(7):
        d = week_start + timedelta(days=i)
        day_rec = merged.get(d)
        if day_rec and day_rec["sessions"]:
            days.append({
                "date_iso": d.isoformat(),
                "date_label": day_rec["date_label"],
                "is_today": d == today_est,
                "is_past": d < today_est,
                "sessions": day_rec["sessions"],
            })

    return {
        "days": days,
        "week_offset": week_offset,
        "week_start": week_start.isoformat(),
        "week_end": week_end.isoformat(),
        "range_label": _format_range(week_start, week_end),
        "live_ok": len(merged) > 0,
    }
