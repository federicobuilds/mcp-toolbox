"""Template 1: Basic resume (pdflatex). Clean single-column article class layout."""

from .base import (
    escape_latex, format_date_range, format_url, get_basics,
    get_section, header_items, join_non_empty, filter_empty,
)


DEFAULT_SECTIONS = ["education", "work", "skills", "projects", "awards"]


def generate(data: dict, options: dict | None = None) -> str:
    options = options or {}
    basics = get_basics(data)
    name = escape_latex(basics.get("name", ""))

    contact = " $\\cdot$ ".join(
        escape_latex(i) for i in header_items(basics)
    )

    margin = options.get("margin", "0.8in")
    font_size = options.get("font_size", "11pt")
    section_order = options.get("sections", DEFAULT_SECTIONS)

    # Section generator mapping
    section_generators = {
        "education": lambda: _build_education(data),
        "work": lambda: _build_work(data),
        "skills": lambda: _build_skills(data),
        "projects": lambda: _build_projects(data),
        "awards": lambda: _build_awards(data),
        "profile": lambda: _build_profile(data),
    }

    sections = []
    for sec_name in section_order:
        gen = section_generators.get(sec_name)
        if gen:
            result = gen()
            if result:
                sections.append(result)

    body = "\n\n".join(sections)

    return rf"""\documentclass[{font_size}]{{article}}
\usepackage[utf8]{{inputenc}}
\usepackage[T1]{{fontenc}}
\usepackage{{geometry}}
\geometry{{letterpaper, margin={margin}}}
\usepackage{{amsmath,amssymb,textcomp}}
\usepackage[hidelinks]{{hyperref}}
\usepackage{{tabularx}}

\pagestyle{{empty}}
\setlength{{\parindent}}{{0pt}}

\begin{{document}}

\begin{{center}}
{{\Huge \scshape {name}}} \\[4pt]
{contact}
\end{{center}}

{body}

\end{{document}}
"""


def _build_education(data):
    edu = get_section(data, "education")
    if not edu:
        return None
    entries = []
    for e in edu:
        inst = escape_latex(e.get("institution", ""))
        area = escape_latex(e.get("area", ""))
        study = escape_latex(e.get("studyType", ""))
        dates = escape_latex(format_date_range(e.get("startDate"), e.get("endDate")))
        loc = escape_latex(e.get("location", ""))
        gpa = escape_latex(e.get("score", e.get("gpa", "")))
        degree = join_non_empty([study, area], " in ")
        right = join_non_empty([loc, dates], " | ")
        line = f"\\begin{{tabularx}}{{\\textwidth}}{{X r}}\n\\textbf{{{inst}}} & {right} \\\\\n"
        if degree or gpa:
            left = f"\\textit{{{degree}}}" if degree else ""
            right_gpa = f"GPA: {gpa}" if gpa else ""
            line += f"{left} & {right_gpa} \\\\\n"
        line += "\\end{tabularx}"
        entries.append(line)
    return _section("Education", "\n\\vspace{2pt}\n".join(entries))


def _build_work(data):
    work = get_section(data, "work")
    if not work:
        return None
    entries = []
    for w in work:
        company = escape_latex(w.get("name", w.get("company", "")))
        pos = escape_latex(w.get("position", ""))
        dates = escape_latex(format_date_range(w.get("startDate"), w.get("endDate")))
        loc = escape_latex(w.get("location", ""))
        right = join_non_empty([loc, dates], " | ")
        entry = f"\\begin{{tabularx}}{{\\textwidth}}{{X r}}\n\\textbf{{{company}}} & {right} \\\\\n\\textit{{{pos}}} & \\\\\n\\end{{tabularx}}\n"
        highlights = filter_empty(w.get("highlights", []))
        if highlights:
            entry += "\\begin{itemize}\\setlength{\\itemsep}{0pt}\n"
            for h in highlights:
                entry += f"  \\item {escape_latex(h)}\n"
            entry += "\\end{itemize}\n"
        entries.append(entry)
    return _section("Experience", "\n".join(entries))


def _build_skills(data):
    skills = get_section(data, "skills")
    if not skills:
        return None
    lines = []
    for s in skills:
        name_s = escape_latex(s.get("name", ""))
        kw = ", ".join(escape_latex(k) for k in filter_empty(s.get("keywords", [])))
        if name_s and kw:
            lines.append(f"\\textbf{{{name_s}:}} {kw}")
        elif kw:
            lines.append(kw)
    if not lines:
        return None
    return _section("Skills", " \\\\\n".join(lines))


def _build_projects(data):
    projects = get_section(data, "projects")
    if not projects:
        return None
    entries = []
    for p in projects:
        pname = escape_latex(p.get("name", ""))
        desc = escape_latex(p.get("description", ""))
        kw = ", ".join(escape_latex(k) for k in filter_empty(p.get("keywords", [])))
        url = p.get("url", "")
        dates = escape_latex(format_date_range(p.get("startDate"), p.get("endDate")))
        header = f"\\textbf{{{pname}}}"
        if url:
            header += f" | {format_url(url, url)}"
        if dates:
            header += f" \\hfill {dates}"
        entry = header + " \\\\\n"
        if desc:
            entry += f"{desc}\n"
        if kw:
            entry += f"\\textit{{{kw}}}\n"
        entries.append(entry)
    return _section("Projects", "\n\\vspace{4pt}\n".join(entries))


def _build_awards(data):
    awards = get_section(data, "awards")
    if not awards:
        return None
    entries = []
    for a in awards:
        title = escape_latex(a.get("title", ""))
        awarder = escape_latex(a.get("awarder", ""))
        date = escape_latex(a.get("date", ""))
        summary = escape_latex(a.get("summary", ""))
        entry = f"\\textbf{{{title}}}"
        if awarder:
            entry += f" -- {awarder}"
        if date:
            entry += f" \\hfill {date}"
        entry += " \\\\\n"
        if summary:
            entry += f"{summary}\n"
        entries.append(entry)
    return _section("Awards", "\n\\vspace{4pt}\n".join(entries))


def _build_profile(data):
    basics = get_basics(data)
    summary = basics.get("summary", "")
    if not summary:
        return None
    return _section("Profile", escape_latex(summary))


def _section(title: str, content: str) -> str:
    return (
        f"\\section*{{{title}}}\n"
        f"\\hrule\n"
        f"\\vspace{{6pt}}\n"
        f"{content}"
    )
