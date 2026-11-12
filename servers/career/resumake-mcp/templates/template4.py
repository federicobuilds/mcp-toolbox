"""Template 4: Deedy resume (xelatex). Requires deedy-resume-openfont.cls."""

from .base import (
    escape_latex, format_date_range, format_url, get_basics,
    get_section, header_items, join_non_empty, filter_empty,
)


def generate(data: dict, options: dict | None = None) -> str:
    basics = get_basics(data)
    name = basics.get("name", "")
    name_parts = name.split(" ", 1) if name else ["", ""]
    first = escape_latex(name_parts[0])
    last = escape_latex(name_parts[1]) if len(name_parts) > 1 else ""

    contact_items = header_items(basics)
    contact = " | ".join(escape_latex(i) for i in contact_items)

    # Left column content
    left_parts = []

    # Skills in left column
    skills = get_section(data, "skills")
    if skills:
        lines = []
        for s in skills:
            name_s = escape_latex(s.get("name", ""))
            kw = " \\textbullet{} ".join(escape_latex(k) for k in filter_empty(s.get("keywords", [])))
            if name_s:
                lines.append(f"\\subsection{{{name_s}}}")
            if kw:
                lines.append(kw + " \\\\")
        left_parts.append("\\section{Skills}\n" + "\n".join(lines))

    # Education in left column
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
            entry = f"\\subsection{{{inst}}}\n\\descript{{{degree}}}\n\\location{{{dates}}}"
            if gpa:
                entry += f"\nGPA: {gpa}"
            entries.append(entry)
        left_parts.append("\\section{Education}\n" + "\n\\sectionsep\n".join(entries))

    left_content = "\n\\sectionsep\n".join(left_parts)

    # Right column content
    right_parts = []

    work = get_section(data, "work")
    if work:
        entries = []
        for w in work:
            company = escape_latex(w.get("name", w.get("company", "")))
            pos = escape_latex(w.get("position", ""))
            dates = escape_latex(format_date_range(w.get("startDate"), w.get("endDate")))
            loc = escape_latex(w.get("location", ""))
            entry = f"\\runsubsection{{{company}}}\n\\descript{{| {pos}}}\n\\location{{{dates} | {loc}}}\n"
            highlights = filter_empty(w.get("highlights", []))
            if highlights:
                entry += "\\begin{tightemize}\n"
                for h in highlights:
                    entry += f"\\item {escape_latex(h)}\n"
                entry += "\\end{tightemize}\n"
            entries.append(entry)
        right_parts.append("\\section{Experience}\n" + "\\sectionsep\n".join(entries))

    projects = get_section(data, "projects")
    if projects:
        entries = []
        for p in projects:
            pname = escape_latex(p.get("name", ""))
            desc = escape_latex(p.get("description", ""))
            kw = ", ".join(escape_latex(k) for k in filter_empty(p.get("keywords", [])))
            dates = escape_latex(format_date_range(p.get("startDate"), p.get("endDate")))
            entry = f"\\runsubsection{{{pname}}}\n"
            if kw:
                entry += f"\\descript{{| {kw}}}\n"
            if dates:
                entry += f"\\location{{{dates}}}\n"
            if desc:
                entry += f"{desc}\n"
            entries.append(entry)
        right_parts.append("\\section{Projects}\n" + "\\sectionsep\n".join(entries))

    awards = get_section(data, "awards")
    if awards:
        entries = []
        for a in awards:
            title = escape_latex(a.get("title", ""))
            awarder = escape_latex(a.get("awarder", ""))
            date = escape_latex(a.get("date", ""))
            entry = f"\\runsubsection{{{title}}}\n\\descript{{| {awarder}}}\n\\location{{{date}}}"
            entries.append(entry)
        right_parts.append("\\section{Awards}\n" + "\\sectionsep\n".join(entries))

    right_content = "\n\\sectionsep\n".join(right_parts)

    return rf"""%% NOTE: This template requires deedy-resume-openfont.cls
%% Get it from: https://github.com/deedy/Deedy-Resume
\documentclass[]{deedy-resume-openfont}

\begin{{document}}

\namesection{{{first}}}{{{last}}}{{
{contact}
}}

\begin{{minipage}}[t]{{0.33\textwidth}}
{left_content}
\end{{minipage}}
\hfill
\begin{{minipage}}[t]{{0.66\textwidth}}
{right_content}
\end{{minipage}}

\end{{document}}
"""
