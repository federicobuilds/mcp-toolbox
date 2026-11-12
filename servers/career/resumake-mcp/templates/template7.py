"""Template 7: ModernCV Classic (pdflatex). Blue color theme."""

from .base import (
    escape_latex, format_date_range, format_date, get_basics,
    get_section, filter_empty, join_non_empty, get_location_str,
)


def generate(data: dict, options: dict | None = None) -> str:
    basics = get_basics(data)
    name = basics.get("name", "")
    name_parts = name.split(" ", 1) if name else ["", ""]
    first = escape_latex(name_parts[0])
    last = escape_latex(name_parts[1]) if len(name_parts) > 1 else ""

    header_lines = []
    if basics.get("label"):
        header_lines.append(f"\\title{{{escape_latex(basics['label'])}}}")
    loc = basics.get("location", {})
    addr_parts = []
    if loc.get("address"):
        addr_parts.append(escape_latex(loc["address"]))
    city_region = join_non_empty([loc.get("city"), loc.get("region")])
    if city_region:
        addr_parts.append(escape_latex(city_region))
    if addr_parts:
        header_lines.append(f"\\address{{{addr_parts[0]}}}" + (f"{{{addr_parts[1]}}}" if len(addr_parts) > 1 else ""))
    if basics.get("phone"):
        header_lines.append(f"\\phone[mobile]{{{escape_latex(basics['phone'])}}}")
    if basics.get("email"):
        header_lines.append(f"\\email{{{escape_latex(basics['email'])}}}")
    if basics.get("url"):
        header_lines.append(f"\\homepage{{{escape_latex(basics['url'])}}}")
    
    profiles = basics.get("profiles", [])
    for p in (profiles or []):
        network = (p.get("network", "") or "").lower()
        url = p.get("url", "")
        if network == "linkedin" and url:
            header_lines.append(f"\\social[linkedin]{{{escape_latex(p.get('username', ''))}}}")
        elif network == "github" and url:
            header_lines.append(f"\\social[github]{{{escape_latex(p.get('username', ''))}}}")
        elif network == "twitter" and url:
            header_lines.append(f"\\social[twitter]{{{escape_latex(p.get('username', ''))}}}")

    header = "\n".join(header_lines)

    sections = []

    edu = get_section(data, "education")
    if edu:
        entries = []
        for e in edu:
            inst = escape_latex(e.get("institution", ""))
            area = escape_latex(e.get("area", ""))
            study = escape_latex(e.get("studyType", ""))
            dates = format_date_range(e.get("startDate"), e.get("endDate"))
            gpa = escape_latex(e.get("score", e.get("gpa", "")))
            degree = join_non_empty([study, area], " in ")
            desc = f"GPA: {gpa}" if gpa else ""
            entries.append(
                f"  \\cventry{{{escape_latex(dates)}}}{{{degree}}}{{{inst}}}{{}}{{}}{{{desc}}}"
            )
        sections.append("\\section{Education}\n" + "\n".join(entries))

    work = get_section(data, "work")
    if work:
        entries = []
        for w in work:
            company = escape_latex(w.get("name", w.get("company", "")))
            pos = escape_latex(w.get("position", ""))
            dates = format_date_range(w.get("startDate"), w.get("endDate"))
            loc_w = escape_latex(w.get("location", ""))
            highlights = filter_empty(w.get("highlights", []))
            desc = ""
            if highlights:
                items = "\\newline{}".join(f"-- {escape_latex(h)}" for h in highlights)
                desc = items
            entries.append(
                f"  \\cventry{{{escape_latex(dates)}}}{{{pos}}}{{{company}}}{{{loc_w}}}{{}}{{{desc}}}"
            )
        sections.append("\\section{Experience}\n" + "\n".join(entries))

    skills = get_section(data, "skills")
    if skills:
        items = []
        for s in skills:
            name_s = escape_latex(s.get("name", ""))
            kw = ", ".join(escape_latex(k) for k in filter_empty(s.get("keywords", [])))
            if name_s:
                items.append(f"  \\cvitem{{{name_s}}}{{{kw}}}")
        if items:
            sections.append("\\section{Skills}\n" + "\n".join(items))

    projects = get_section(data, "projects")
    if projects:
        entries = []
        for p in projects:
            pname = escape_latex(p.get("name", ""))
            desc = escape_latex(p.get("description", ""))
            dates = format_date_range(p.get("startDate"), p.get("endDate"))
            entries.append(
                f"  \\cventry{{{escape_latex(dates)}}}{{{pname}}}{{}}{{}}{{}}{{{desc}}}"
            )
        sections.append("\\section{Projects}\n" + "\n".join(entries))

    awards = get_section(data, "awards")
    if awards:
        entries = []
        for a in awards:
            title = escape_latex(a.get("title", ""))
            awarder = escape_latex(a.get("awarder", ""))
            date = escape_latex(a.get("date", ""))
            summary = escape_latex(a.get("summary", ""))
            entries.append(
                f"  \\cventry{{{date}}}{{{title}}}{{{awarder}}}{{}}{{}}{{{summary}}}"
            )
        sections.append("\\section{Awards}\n" + "\n".join(entries))

    body = "\n\n".join(sections)

    return rf"""\documentclass[11pt,letterpaper,sans]{{moderncv}}
\moderncvstyle{{classic}}
\moderncvcolor{{blue}}

\usepackage[scale=0.75]{{geometry}}
\usepackage[utf8]{{inputenc}}

\name{{{first}}}{{{last}}}
{header}

\begin{{document}}
\makecvtitle

{body}

\end{{document}}
"""
