"""Template 9: Color Boxes resume (pdflatex). Black date badges with white text."""

from .base import (
    escape_latex, format_date_range, format_date, format_url, get_basics,
    get_section, header_items, join_non_empty, filter_empty,
)


def generate(data: dict, options: dict | None = None) -> str:
    basics = get_basics(data)
    name = escape_latex(basics.get("name", ""))
    contact = " $\\cdot$ ".join(escape_latex(i) for i in header_items(basics))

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
            loc = escape_latex(e.get("location", ""))
            gpa = escape_latex(e.get("score", e.get("gpa", "")))
            degree = join_non_empty([study, area], " in ")
            desc = ""
            if gpa:
                desc = f"GPA: {gpa}"
            entries.append(f"\\EducationEntry{{{inst}}}{{{dates}}}{{{degree}}}{{{desc}}}")
        sections.append(_section("Education", "\n\\vspace{6pt}\n".join(entries)))

    # Work
    work = get_section(data, "work")
    if work:
        entries = []
        for w in work:
            company = escape_latex(w.get("name", w.get("company", "")))
            pos = escape_latex(w.get("position", ""))
            dates = escape_latex(format_date_range(w.get("startDate"), w.get("endDate")))
            loc = escape_latex(w.get("location", ""))
            highlights = filter_empty(w.get("highlights", []))
            hl_text = ""
            if highlights:
                hl_text = "\\begin{itemize}[nosep,leftmargin=*]\n"
                for h in highlights:
                    hl_text += f"  \\item {escape_latex(h)}\n"
                hl_text += "\\end{itemize}"
            entries.append(f"\\WorkEntry{{{company}}}{{{dates}}}{{{pos}}}{{{loc}}}{{{hl_text}}}")
        sections.append(_section("Experience", "\n\\vspace{6pt}\n".join(entries)))

    # Skills
    skills = get_section(data, "skills")
    if skills:
        lines = []
        for s in skills:
            name_s = escape_latex(s.get("name", ""))
            kw = ", ".join(escape_latex(k) for k in filter_empty(s.get("keywords", [])))
            if name_s and kw:
                lines.append(f"\\textbf{{{name_s}:}} {kw}")
        if lines:
            sections.append(_section("Skills", " \\\\\n".join(lines)))

    # Projects
    projects = get_section(data, "projects")
    if projects:
        entries = []
        for p in projects:
            pname = escape_latex(p.get("name", ""))
            desc = escape_latex(p.get("description", ""))
            kw = ", ".join(escape_latex(k) for k in filter_empty(p.get("keywords", [])))
            dates = escape_latex(format_date_range(p.get("startDate"), p.get("endDate")))
            url = p.get("url", "")
            url_str = format_url(url, url) if url else ""
            entries.append(f"\\ProjectEntry{{{pname}}}{{{dates}}}{{{kw}}}{{{desc}}}{{{url_str}}}")
        sections.append(_section("Projects", "\n\\vspace{6pt}\n".join(entries)))

    # Awards
    awards = get_section(data, "awards")
    if awards:
        entries = []
        for a in awards:
            title = escape_latex(a.get("title", ""))
            awarder = escape_latex(a.get("awarder", ""))
            date = escape_latex(a.get("date", ""))
            summary = escape_latex(a.get("summary", ""))
            entries.append(f"\\AwardEntry{{{title}}}{{{date}}}{{{awarder}}}{{{summary}}}")
        sections.append(_section("Awards", "\n\\vspace{6pt}\n".join(entries)))

    body = "\n\n".join(sections)

    return rf"""\documentclass[11pt]{{article}}
\usepackage[utf8]{{inputenc}}
\usepackage[T1]{{fontenc}}
\usepackage{{lmodern}}
\usepackage{{geometry}}
\geometry{{letterpaper, margin=0.75in, textheight=700px}}
\usepackage[hidelinks]{{hyperref}}
\usepackage{{xcolor}}
\usepackage{{enumitem}}
\usepackage{{titlesec}}

% Font: lmodern body, phv (Helvetica) for headings
\renewcommand{{\familydefault}}{{\rmdefault}}
\newcommand{{\headingfont}}{{\fontfamily{{phv}}\selectfont}}

\pagestyle{{empty}}
\setlength{{\parindent}}{{0pt}}

% Section formatting
\titleformat{{\section}}{{\Large\headingfont\bfseries}}{{}}{{0em}}{{}}[\titlerule]
\titlespacing{{\section}}{{0pt}}{{10pt}}{{6pt}}

% Custom entry macros
\newcommand{{\datebox}}[1]{{%
  \colorbox{{black}}{{\textcolor{{white}}{{\small\textbf{{#1}}}}}}%
}}

\newcommand{{\EducationEntry}}[4]{{%
  \noindent\datebox{{#2}} \textbf{{#1}} \\
  \textit{{#3}} \\
  #4
  \par\vspace{{4pt}}
}}

\newcommand{{\WorkEntry}}[5]{{%
  \noindent\datebox{{#2}} \textbf{{#1}} -- \textit{{#3}} \hfill #4 \\
  #5
  \par\vspace{{4pt}}
}}

\newcommand{{\ProjectEntry}}[5]{{%
  \noindent\datebox{{#2}} \textbf{{#1}} \\
  \textit{{#3}} \\
  #4 \\
  #5
  \par\vspace{{4pt}}
}}

\newcommand{{\AwardEntry}}[4]{{%
  \noindent\datebox{{#2}} \textbf{{#1}} -- #3 \\
  #4
  \par\vspace{{4pt}}
}}

\begin{{document}}

\begin{{center}}
{{\Huge \headingfont \bfseries {name}}} \\[4pt]
{contact}
\end{{center}}

\vspace{{8pt}}

{body}

\end{{document}}
"""


def _section(title: str, content: str) -> str:
    return f"\\section*{{{title}}}\n{content}"
