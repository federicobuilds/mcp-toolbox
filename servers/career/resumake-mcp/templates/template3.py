"""Template 3: Two-Column resume (pdflatex). 0.25/0.75 split."""

from .base import (
    escape_latex, format_date_range, format_url, get_basics,
    get_section, header_items, join_non_empty, filter_empty,
)


def generate(data: dict, options: dict | None = None) -> str:
    basics = get_basics(data)
    name = escape_latex(basics.get("name", ""))
    contact = " $\\cdot$ ".join(escape_latex(i) for i in header_items(basics))

    # Left column: skills
    left_content = ""
    skills = get_section(data, "skills")
    if skills:
        lines = []
        for s in skills:
            name_s = escape_latex(s.get("name", ""))
            kw = filter_empty(s.get("keywords", []))
            if name_s:
                lines.append(f"\\textbf{{{name_s}}}")
            for k in kw:
                lines.append(f"  {escape_latex(k)}")
            lines.append("")
        left_content = "\n".join(lines)

    # Right column: education, work, projects, awards
    right_parts = []

    edu = get_section(data, "education")
    if edu:
        entries = []
        for e in edu:
            inst = escape_latex(e.get("institution", ""))
            area = escape_latex(e.get("area", ""))
            study = escape_latex(e.get("studyType", ""))
            dates = escape_latex(format_date_range(e.get("startDate"), e.get("endDate")))
            loc = escape_latex(e.get("location", ""))
            degree = join_non_empty([study, area], " in ")
            right_side = join_non_empty([loc, dates], " | ")
            entry = f"\\textbf{{{inst}}} \\hfill {right_side} \\\\\n"
            if degree:
                entry += f"\\textit{{{degree}}}"
            gpa = escape_latex(e.get("score", e.get("gpa", "")))
            if gpa:
                entry += f" \\hfill GPA: {gpa}"
            entries.append(entry)
        right_parts.append(_section("Education", "\n\\vspace{4pt}\n".join(entries)))

    work = get_section(data, "work")
    if work:
        entries = []
        for w in work:
            company = escape_latex(w.get("name", w.get("company", "")))
            pos = escape_latex(w.get("position", ""))
            dates = escape_latex(format_date_range(w.get("startDate"), w.get("endDate")))
            loc = escape_latex(w.get("location", ""))
            right_side = join_non_empty([loc, dates], " | ")
            entry = f"\\textbf{{{company}}} \\hfill {right_side} \\\\\n\\textit{{{pos}}}\n"
            highlights = filter_empty(w.get("highlights", []))
            if highlights:
                entry += "\\begin{itemize}\\setlength{\\itemsep}{0pt}\n"
                for h in highlights:
                    entry += f"  \\item {escape_latex(h)}\n"
                entry += "\\end{itemize}\n"
            entries.append(entry)
        right_parts.append(_section("Experience", "\n".join(entries)))

    projects = get_section(data, "projects")
    if projects:
        entries = []
        for p in projects:
            pname = escape_latex(p.get("name", ""))
            desc = escape_latex(p.get("description", ""))
            dates = escape_latex(format_date_range(p.get("startDate"), p.get("endDate")))
            header = f"\\textbf{{{pname}}}"
            if dates:
                header += f" \\hfill {dates}"
            entry = header + " \\\\\n"
            if desc:
                entry += f"{desc}\n"
            entries.append(entry)
        right_parts.append(_section("Projects", "\n\\vspace{4pt}\n".join(entries)))

    awards = get_section(data, "awards")
    if awards:
        entries = []
        for a in awards:
            title = escape_latex(a.get("title", ""))
            awarder = escape_latex(a.get("awarder", ""))
            date = escape_latex(a.get("date", ""))
            entry = f"\\textbf{{{title}}}"
            if awarder:
                entry += f" -- {awarder}"
            if date:
                entry += f" \\hfill {date}"
            entries.append(entry)
        right_parts.append(_section("Awards", " \\\\\n".join(entries)))

    right_content = "\n\n".join(right_parts)

    return rf"""\documentclass[11pt]{{article}}
\usepackage[utf8]{{inputenc}}
\usepackage[T1]{{fontenc}}
\usepackage{{geometry}}
\geometry{{letterpaper, margin=0.5in}}
\usepackage[hidelinks]{{hyperref}}
\usepackage{{enumitem}}

\pagestyle{{empty}}
\setlength{{\parindent}}{{0pt}}

\begin{{document}}

\begin{{center}}
{{\Huge \scshape {name}}} \\[4pt]
{contact}
\end{{center}}

\vspace{{8pt}}

\noindent
\begin{{minipage}}[t]{{0.24\textwidth}}
\raggedright
{left_content}
\end{{minipage}}%
\hfill
\begin{{minipage}}[t]{{0.74\textwidth}}
{right_content}
\end{{minipage}}

\end{{document}}
"""


def _section(title: str, content: str) -> str:
    return (
        f"\\subsection*{{{title}}}\n"
        f"\\hrule\n"
        f"\\vspace{{4pt}}\n"
        f"{content}"
    )
