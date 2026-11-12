"""Template 5: Helvetica/Res resume (xelatex). Requires res.cls."""

from .base import (
    escape_latex, format_date_range, get_basics,
    get_section, header_items, join_non_empty, filter_empty,
)


def generate(data: dict, options: dict | None = None) -> str:
    basics = get_basics(data)
    name = escape_latex(basics.get("name", ""))
    
    address_parts = []
    loc = basics.get("location", {})
    if loc:
        addr = join_non_empty([loc.get("city"), loc.get("region"), loc.get("countryCode")])
        if addr:
            address_parts.append(f"\\address{{{escape_latex(addr)}}}")
    if basics.get("phone"):
        address_parts.append(f"\\address{{{escape_latex(basics['phone'])}}}")
    if basics.get("email"):
        address_parts.append(f"\\address{{{escape_latex(basics['email'])}}}")
    
    addresses = "\n".join(address_parts)

    sections = []

    # Education
    edu = get_section(data, "education")
    if edu:
        entries = []
        for e in edu:
            inst = escape_latex(e.get("institution", ""))
            area = escape_latex(e.get("area", ""))
            study = escape_latex(e.get("studyType", ""))
            dates = escape_latex(format_date_range(e.get("startDate"), e.get("endDate")))
            gpa = escape_latex(e.get("score", e.get("gpa", "")))
            degree = join_non_empty([study, area], " in ")
            entry = f"{{\\bf {inst}}} \\hfill {dates} \\\\\n"
            if degree:
                entry += f"{degree}"
            if gpa:
                entry += f" \\hfill GPA: {gpa}"
            entries.append(entry)
        sections.append(f"\\begin{{rSection}}{{Education}}\n" + "\n\\smallskip\n".join(entries) + "\n\\end{rSection}")

    # Work
    work = get_section(data, "work")
    if work:
        entries = []
        for w in work:
            company = escape_latex(w.get("name", w.get("company", "")))
            pos = escape_latex(w.get("position", ""))
            dates = escape_latex(format_date_range(w.get("startDate"), w.get("endDate")))
            loc_w = escape_latex(w.get("location", ""))
            entry = f"\\begin{{rSubsection}}{{{company}}}{{{dates}}}{{{pos}}}{{{loc_w}}}\n"
            highlights = filter_empty(w.get("highlights", []))
            for h in highlights:
                entry += f"\\item {escape_latex(h)}\n"
            entry += "\\end{rSubsection}"
            entries.append(entry)
        sections.append(f"\\begin{{rSection}}{{Experience}}\n" + "\n".join(entries) + "\n\\end{rSection}")

    # Skills
    skills = get_section(data, "skills")
    if skills:
        lines = []
        for s in skills:
            name_s = escape_latex(s.get("name", ""))
            kw = ", ".join(escape_latex(k) for k in filter_empty(s.get("keywords", [])))
            if name_s and kw:
                lines.append(f"{{\\bf {name_s}:}} {kw}")
        if lines:
            sections.append(f"\\begin{{rSection}}{{Skills}}\n" + " \\\\\n".join(lines) + "\n\\end{rSection}")

    # Projects
    projects = get_section(data, "projects")
    if projects:
        entries = []
        for p in projects:
            pname = escape_latex(p.get("name", ""))
            desc = escape_latex(p.get("description", ""))
            dates = escape_latex(format_date_range(p.get("startDate"), p.get("endDate")))
            entry = f"\\begin{{rSubsection}}{{{pname}}}{{{dates}}}{{}}{{}}\n"
            if desc:
                entry += f"\\item {desc}\n"
            entry += "\\end{rSubsection}"
            entries.append(entry)
        sections.append(f"\\begin{{rSection}}{{Projects}}\n" + "\n".join(entries) + "\n\\end{rSection}")

    # Awards
    awards = get_section(data, "awards")
    if awards:
        entries = []
        for a in awards:
            title = escape_latex(a.get("title", ""))
            awarder = escape_latex(a.get("awarder", ""))
            date = escape_latex(a.get("date", ""))
            entries.append(f"{{\\bf {title}}} -- {awarder} \\hfill {date}")
        sections.append(f"\\begin{{rSection}}{{Awards}}\n" + " \\\\\n".join(entries) + "\n\\end{rSection}")

    body = "\n\n".join(sections)

    return rf"""%% NOTE: This template requires res.cls
%% It is commonly available in TeX distributions or from CTAN
\documentclass[line,margin]{{res}}
\usepackage{{helvetica}}
\usepackage[hidelinks]{{hyperref}}

\name{{{name}}}
{addresses}

\begin{{document}}
\begin{{resume}}

{body}

\end{{resume}}
\end{{document}}
"""
