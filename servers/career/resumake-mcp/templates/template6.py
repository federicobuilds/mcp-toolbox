"""Template 6: Minimal resume (xelatex). Crimson Text + Montserrat, golden-ratio spacing."""

from .base import (
    escape_latex, format_date_range, format_url, get_basics,
    get_section, header_items, join_non_empty, filter_empty,
)


def generate(data: dict, options: dict | None = None) -> str:
    basics = get_basics(data)
    name = escape_latex(basics.get("name", ""))
    contact = " \\hspace{1em} ".join(escape_latex(i) for i in header_items(basics))

    sections = []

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
            entry = f"\\entry{{{dates}}}{{{inst}}}{{{degree}}}{{"
            if gpa:
                entry += f"GPA: {gpa}"
            entry += "}"
            entries.append(entry)
        sections.append(f"\\section{{Education}}\n" + "\n".join(entries))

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
            entry = f"\\entry{{{dates}}}{{{company}}}{{{pos}, {loc}}}{{{hl_text}}}"
            entries.append(entry)
        sections.append(f"\\section{{Experience}}\n" + "\n".join(entries))

    skills = get_section(data, "skills")
    if skills:
        lines = []
        for s in skills:
            name_s = escape_latex(s.get("name", ""))
            kw = ", ".join(escape_latex(k) for k in filter_empty(s.get("keywords", [])))
            if name_s and kw:
                lines.append(f"\\textbf{{{name_s}:}} {kw}")
        if lines:
            sections.append(f"\\section{{Skills}}\n" + " \\\\\n".join(lines))

    projects = get_section(data, "projects")
    if projects:
        entries = []
        for p in projects:
            pname = escape_latex(p.get("name", ""))
            desc = escape_latex(p.get("description", ""))
            dates = escape_latex(format_date_range(p.get("startDate"), p.get("endDate")))
            entries.append(f"\\entry{{{dates}}}{{{pname}}}{{}}{{{desc}}}")
        sections.append(f"\\section{{Projects}}\n" + "\n".join(entries))

    awards = get_section(data, "awards")
    if awards:
        entries = []
        for a in awards:
            title = escape_latex(a.get("title", ""))
            awarder = escape_latex(a.get("awarder", ""))
            date = escape_latex(a.get("date", ""))
            summary = escape_latex(a.get("summary", ""))
            entries.append(f"\\entry{{{date}}}{{{title}}}{{{awarder}}}{{{summary}}}")
        sections.append(f"\\section{{Awards}}\n" + "\n".join(entries))

    body = "\n\n".join(sections)

    return rf"""%% NOTE: This template uses a custom minimal-resume style.
%% It defines an \entry command and uses Crimson Text + Montserrat fonts.
%% Requires: fontspec, xelatex
\documentclass[11pt]{{article}}
\usepackage{{fontspec}}
\usepackage{{geometry}}
\geometry{{letterpaper, margin=0.75in}}
\usepackage[hidelinks]{{hyperref}}
\usepackage{{enumitem}}
\usepackage{{titlesec}}

% Fonts
\setmainfont{{Crimson Text}}[
  BoldFont = {{Crimson Text Bold}},
  ItalicFont = {{Crimson Text Italic}},
]
\setsansfont{{Montserrat}}[
  BoldFont = {{Montserrat Bold}},
]

% Section formatting
\titleformat{{\section}}{{\Large\sffamily\bfseries}}{{}}{{0em}}{{}}[\titlerule]
\titlespacing{{\section}}{{0pt}}{{12pt}}{{6pt}}

% Entry command: \entry{{dates}}{{title}}{{subtitle}}{{body}}
\newcommand{{\entry}}[4]{{%
  \noindent\textbf{{#2}} \hfill \textit{{#1}} \\
  \ifx&#3&\else\textit{{#3}} \\\fi
  \ifx&#4&\else #4 \\\fi
  \vspace{{6pt}}
}}

\pagestyle{{empty}}
\setlength{{\parindent}}{{0pt}}

\begin{{document}}

\begin{{center}}
{{\Huge \sffamily \bfseries {name}}} \\[6pt]
{contact}
\end{{center}}

\vspace{{12pt}}

{body}

\end{{document}}
"""
