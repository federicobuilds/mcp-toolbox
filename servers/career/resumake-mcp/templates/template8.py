"""Template 8: McDowell CV (xelatex). Requires mcdowellcv.cls."""

from .base import (
    escape_latex, format_date_range, get_basics,
    get_section, filter_empty, join_non_empty, get_location_str,
)


def generate(data: dict, options: dict | None = None) -> str:
    basics = get_basics(data)
    name = escape_latex(basics.get("name", ""))
    
    contact_parts = []
    if basics.get("email"):
        contact_parts.append(escape_latex(basics["email"]))
    if basics.get("phone"):
        contact_parts.append(escape_latex(basics["phone"]))
    loc = get_location_str(basics)
    if loc:
        contact_parts.append(escape_latex(loc))
    if basics.get("url"):
        contact_parts.append(escape_latex(basics["url"]))

    # mcdowellcv uses \name, \address (up to 3 lines)
    addr_lines = []
    for i in range(0, len(contact_parts), 1):
        addr_lines.append(contact_parts[i])
    
    address_cmds = ""
    if len(addr_lines) >= 1:
        address_cmds += f"\\address{{{addr_lines[0]}}}\n"
    if len(addr_lines) >= 2:
        address_cmds += f"\\address{{{addr_lines[1]}}}\n"
    if len(addr_lines) >= 3:
        remaining = " \\linebreak ".join(addr_lines[2:])
        address_cmds += f"\\address{{{remaining}}}\n"

    sections = []

    edu = get_section(data, "education")
    if edu:
        entries = []
        for e in edu:
            inst = escape_latex(e.get("institution", ""))
            area = escape_latex(e.get("area", ""))
            study = escape_latex(e.get("studyType", ""))
            dates = escape_latex(format_date_range(e.get("startDate"), e.get("endDate")))
            loc_e = escape_latex(e.get("location", ""))
            gpa = escape_latex(e.get("score", e.get("gpa", "")))
            degree = join_non_empty([study, area], " in ")
            entry = f"  \\cvsubsection{{{inst}}}{{{loc_e}}}{{{degree}}}{{{dates}}}"
            if gpa:
                entry += f"\n  GPA: {gpa}"
            entries.append(entry)
        sections.append("\\begin{cvsection}{Education}\n" + "\n".join(entries) + "\n\\end{cvsection}")

    work = get_section(data, "work")
    if work:
        entries = []
        for w in work:
            company = escape_latex(w.get("name", w.get("company", "")))
            pos = escape_latex(w.get("position", ""))
            dates = escape_latex(format_date_range(w.get("startDate"), w.get("endDate")))
            loc_w = escape_latex(w.get("location", ""))
            entry = f"  \\cvsubsection{{{company}}}{{{loc_w}}}{{{pos}}}{{{dates}}}\n"
            highlights = filter_empty(w.get("highlights", []))
            if highlights:
                entry += "  \\begin{itemize}\n"
                for h in highlights:
                    entry += f"    \\item {escape_latex(h)}\n"
                entry += "  \\end{itemize}\n"
            entries.append(entry)
        sections.append("\\begin{cvsection}{Experience}\n" + "\n".join(entries) + "\n\\end{cvsection}")

    skills = get_section(data, "skills")
    if skills:
        lines = []
        for s in skills:
            name_s = escape_latex(s.get("name", ""))
            kw = ", ".join(escape_latex(k) for k in filter_empty(s.get("keywords", [])))
            if name_s and kw:
                lines.append(f"  \\textbf{{{name_s}:}} {kw}")
        if lines:
            sections.append("\\begin{cvsection}{Skills}\n" + " \\\\\n".join(lines) + "\n\\end{cvsection}")

    projects = get_section(data, "projects")
    if projects:
        entries = []
        for p in projects:
            pname = escape_latex(p.get("name", ""))
            desc = escape_latex(p.get("description", ""))
            dates = escape_latex(format_date_range(p.get("startDate"), p.get("endDate")))
            entry = f"  \\cvsubsection{{{pname}}}{{}}{{}}{{{dates}}}\n"
            if desc:
                entry += f"  {desc}\n"
            entries.append(entry)
        sections.append("\\begin{cvsection}{Projects}\n" + "\n".join(entries) + "\n\\end{cvsection}")

    awards = get_section(data, "awards")
    if awards:
        entries = []
        for a in awards:
            title = escape_latex(a.get("title", ""))
            awarder = escape_latex(a.get("awarder", ""))
            date = escape_latex(a.get("date", ""))
            entries.append(f"  \\cvsubsection{{{title}}}{{{awarder}}}{{}}{{{date}}}")
        sections.append("\\begin{cvsection}{Awards}\n" + "\n".join(entries) + "\n\\end{cvsection}")

    body = "\n\n".join(sections)

    return rf"""%% NOTE: This template requires mcdowellcv.cls
%% Get it from: https://github.com/dnl-blkv/mcdowell-cv
\documentclass[11pt]{{mcdowellcv}}

\usepackage[left=0.75in,top=0.6in,right=0.75in,bottom=0.6in]{{geometry}}

\name{{{name}}}
{address_cmds}

\begin{{document}}
\makeheader

{body}

\end{{document}}
"""
