"""Template 2: Awesome-CV style (xelatex). Requires awesome-cv.cls."""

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
    
    email = basics.get("email", "")
    phone = basics.get("phone", "")
    loc = get_location_str(basics)
    url = basics.get("url", "")
    
    header_lines = []
    if loc:
        header_lines.append(f"\\address{{{escape_latex(loc)}}}")
    if phone:
        header_lines.append(f"\\mobile{{{escape_latex(phone)}}}")
    if email:
        header_lines.append(f"\\email{{{escape_latex(email)}}}")
    if url:
        header_lines.append(f"\\homepage{{{escape_latex(url)}}}")
    
    profiles = basics.get("profiles", [])
    for p in (profiles or []):
        network = (p.get("network", "") or "").lower()
        username = escape_latex(p.get("username", ""))
        if network == "github" and username:
            header_lines.append(f"\\github{{{username}}}")
        elif network == "linkedin" and username:
            header_lines.append(f"\\linkedin{{{username}}}")
        elif network == "twitter" and username:
            header_lines.append(f"\\twitter{{{username}}}")

    header = "\n".join(header_lines)

    sections = []

    # Education
    edu = get_section(data, "education")
    if edu:
        entries = []
        for e in edu:
            inst = escape_latex(e.get("institution", ""))
            area = escape_latex(e.get("area", ""))
            study = escape_latex(e.get("studyType", ""))
            dates = format_date_range(e.get("startDate"), e.get("endDate"))
            loc_e = escape_latex(e.get("location", ""))
            gpa = escape_latex(e.get("score", e.get("gpa", "")))
            degree = join_non_empty([study, area], " in ")
            desc = f"GPA: {gpa}" if gpa else ""
            entries.append(
                f"  \\cventry{{{degree}}}{{{inst}}}{{{loc_e}}}{{{escape_latex(dates)}}}{{{desc}}}"
            )
        sections.append(f"\\cvsection{{Education}}\n\\begin{{cventries}}\n" + "\n".join(entries) + "\n\\end{cventries}")

    # Work
    work = get_section(data, "work")
    if work:
        entries = []
        for w in work:
            company = escape_latex(w.get("name", w.get("company", "")))
            pos = escape_latex(w.get("position", ""))
            dates = format_date_range(w.get("startDate"), w.get("endDate"))
            loc_w = escape_latex(w.get("location", ""))
            highlights = filter_empty(w.get("highlights", []))
            hl_str = ""
            if highlights:
                items = "\n".join(f"    \\item {{{escape_latex(h)}}}" for h in highlights)
                hl_str = f"\\begin{{cvitems}}\n{items}\n  \\end{{cvitems}}"
            entries.append(
                f"  \\cventry{{{pos}}}{{{company}}}{{{loc_w}}}{{{escape_latex(dates)}}}{{\n  {hl_str}\n  }}"
            )
        sections.append(f"\\cvsection{{Experience}}\n\\begin{{cventries}}\n" + "\n".join(entries) + "\n\\end{cventries}")

    # Skills
    skills = get_section(data, "skills")
    if skills:
        items = []
        for s in skills:
            name_s = escape_latex(s.get("name", ""))
            kw = ", ".join(escape_latex(k) for k in filter_empty(s.get("keywords", [])))
            if name_s:
                items.append(f"  \\cvskill{{{name_s}}}{{{kw}}}")
        if items:
            sections.append(f"\\cvsection{{Skills}}\n\\begin{{cvskills}}\n" + "\n".join(items) + "\n\\end{cvskills}")

    # Projects
    projects = get_section(data, "projects")
    if projects:
        entries = []
        for p in projects:
            pname = escape_latex(p.get("name", ""))
            desc = escape_latex(p.get("description", ""))
            kw = ", ".join(escape_latex(k) for k in filter_empty(p.get("keywords", [])))
            dates = format_date_range(p.get("startDate"), p.get("endDate"))
            entries.append(
                f"  \\cventry{{{pname}}}{{{kw}}}{{}}{{{escape_latex(dates)}}}{{{desc}}}"
            )
        sections.append(f"\\cvsection{{Projects}}\n\\begin{{cventries}}\n" + "\n".join(entries) + "\n\\end{cventries}")

    # Awards
    awards = get_section(data, "awards")
    if awards:
        entries = []
        for a in awards:
            title = escape_latex(a.get("title", ""))
            awarder = escape_latex(a.get("awarder", ""))
            date = escape_latex(a.get("date", ""))
            summary = escape_latex(a.get("summary", ""))
            entries.append(
                f"  \\cventry{{{title}}}{{{awarder}}}{{}}{{{date}}}{{{summary}}}"
            )
        sections.append(f"\\cvsection{{Awards}}\n\\begin{{cventries}}\n" + "\n".join(entries) + "\n\\end{cventries}")

    body = "\n\n".join(sections)

    return rf"""%% NOTE: This template requires awesome-cv.cls
%% Get it from: https://github.com/posquit0/Awesome-CV
\documentclass[11pt, a4paper]{{awesome-cv}}

\geometry{{left=1.4cm, top=.8cm, right=1.4cm, bottom=1.8cm}}

\name{{{first}}}{{{last}}}
{header}

\begin{{document}}

\makecvheader

{body}

\end{{document}}
"""
