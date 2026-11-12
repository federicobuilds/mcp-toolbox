"""Shared LaTeX utilities for all resume templates."""

import re
from typing import Optional


def escape_latex(text: Optional[str]) -> str:
    """Escape LaTeX special characters in user-provided text."""
    if not text:
        return ""
    text = str(text)
    # Order matters: backslash first
    replacements = [
        ("\\", "\\textbackslash{}"),
        ("&", "\\&"),
        ("%", "\\%"),
        ("$", "\\$"),
        ("#", "\\#"),
        ("_", "\\_"),
        ("{", "\\{"),
        ("}", "\\}"),
        ("~", "\\textasciitilde{}"),
        ("^", "\\textasciicircum{}"),
    ]
    for old, new in replacements:
        text = text.replace(old, new)
    return text


def format_date(date_str: Optional[str]) -> str:
    """Format an ISO date string (YYYY-MM-DD or YYYY-MM or YYYY) to a readable form."""
    if not date_str:
        return ""
    months = [
        "", "Jan", "Feb", "Mar", "Apr", "May", "Jun",
        "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"
    ]
    parts = str(date_str).split("-")
    year = parts[0] if len(parts) >= 1 else ""
    month = ""
    if len(parts) >= 2:
        try:
            month = months[int(parts[1])]
        except (ValueError, IndexError):
            month = parts[1]
    if month:
        return f"{month} {year}"
    return year


def format_date_range(start: Optional[str], end: Optional[str]) -> str:
    """Format a date range like 'Jan 2020 - Mar 2023' or 'Jan 2020 - Present'."""
    s = format_date(start)
    e = format_date(end) if end else "Present"
    if s and e:
        return f"{s} - {e}"
    if s:
        return s
    if e and e != "Present":
        return e
    return ""


def filter_empty(items: Optional[list]) -> list:
    """Remove None/empty entries from a list."""
    if not items:
        return []
    return [i for i in items if i]


def format_url(url: Optional[str], text: Optional[str] = None) -> str:
    """Generate a LaTeX \\href{url}{text} command."""
    if not url:
        return escape_latex(text) if text else ""
    display = text or url
    return f"\\href{{{url}}}{{{escape_latex(display)}}}"


def join_non_empty(items: list, sep: str = ", ") -> str:
    """Join only truthy items with the given separator."""
    return sep.join(str(i) for i in items if i)


def get_basics(data: dict) -> dict:
    """Extract basics section with safe defaults."""
    return data.get("basics", {})


def get_section(data: dict, section: str) -> list:
    """Get a list section, returning empty list if missing."""
    return data.get(section, []) or []


def get_location_str(basics: dict) -> str:
    """Build a location string from basics.location."""
    loc = basics.get("location", {})
    if not loc:
        return ""
    parts = filter_empty([
        loc.get("city"),
        loc.get("region"),
        loc.get("countryCode"),
    ])
    return join_non_empty(parts)


def header_items(basics: dict) -> list:
    """Collect non-empty contact items for header."""
    items = []
    if basics.get("email"):
        items.append(basics["email"])
    if basics.get("phone"):
        items.append(basics["phone"])
    loc = get_location_str(basics)
    if loc:
        items.append(loc)
    if basics.get("url"):
        items.append(basics["url"])
    profiles = basics.get("profiles", [])
    if profiles:
        for p in profiles:
            url = p.get("url", "")
            if url:
                items.append(url)
    return items
