# Resumake MCP Server

An MCP (Model Context Protocol) server that converts JSON Resume data to PDF using LaTeX templates. Replicates the functionality of [Resumake](https://github.com/saadq/resumake.io) as a tool-based API.

## Prerequisites

- **Python 3.12+**
- **uv**
- **TeX Live or MacTeX** with `pdflatex` and `xelatex` commands available on PATH

## Installation

```bash
cd /absolute/path/to/resumake-mcp
uv venv
uv pip install -r requirements.txt
```

Run with `uv run python main.py`.

## MCP Configuration

Add to your Kilo Code MCP settings (Settings > MCP Servers):

```json
{
  "mcpServers": {
    "resumake": {
      "command": "uv",
      "args": ["--directory", "/absolute/path/to/resumake-mcp", "run", "python", "main.py"],
      "env": {}
    }
  }
}
```

## Tools

### 1. `generate_resume`

Generates a PDF from JSON Resume data. Supports dry-run mode, custom margins/font sizes, section reordering, and PDF metadata injection.

**Input:**
```json
{
  "resume_data": { "basics": { "name": "Jane Doe", "email": "jane@example.com" }, "work": [...] },
  "template_name": "basic",
  "output_path": "/path/to/output.pdf",
  "options": {
    "margin": "0.6in",
    "font_size": "10pt",
    "sections": ["profile", "work", "education", "skills"],
    "dry_run": false
  }
}
```

**Output (normal):**
```json
{
  "saved_to": "/path/to/output.pdf",
  "metadata": {
    "page_count": 1,
    "file_size_bytes": 45230,
    "template_used": "basic",
    "engine": "pdflatex",
    "compilation_time_ms": 1523.4
  }
}
```

**Output (dry_run=true):**
```json
{
  "tex_source": "\\documentclass[10pt]{article}...",
  "estimated_lines": 85,
  "dry_run": true
}
```

**Page overflow (page_count > 1):** metadata includes `section_stats` with work_entries, total_work_highlights, education_entries, project_entries, award_entries.

### 2. `list_templates`

Lists all available templates.

**Input:** `{}`

**Output:**
```json
{
  "templates": [
    {
      "name": "basic",
      "description": "Clean, simple single-column resume using standard LaTeX article class",
      "engine": "pdflatex",
      "preview_description": "Centered name in small caps, horizontal rules under section headings, standard serif font"
    }
  ]
}
```

### 3. `validate_resume`

Validates JSON Resume data against the schema.

**Input:**
```json
{
  "resume_data": { "basics": { "name": "Jane Doe" } }
}
```

**Output:**
```json
{
  "valid": true,
  "errors": [],
  "warnings": []
}
```

### 4. `get_template_source`

Returns generated LaTeX source without compiling.

**Input:**
```json
{
  "resume_data": { "basics": { "name": "Jane Doe" } },
  "template_name": "basic"
}
```

**Output:**
```json
{
  "tex_source": "\\documentclass[11pt]{article}\n...",
  "engine": "pdflatex",
  "template_name": "basic"
}
```

### 5. `preview_pdf`

Opens a PDF file in the system's default viewer (Preview.app on macOS).

**Input:**
```json
{
  "file_path": "/path/to/resume.pdf"
}
```

**Output:**
```json
{
  "opened": "/path/to/resume.pdf"
}
```

### 6. `flatten_resume`

Converts a JSON Resume to plain text for ATS scoring. Extracts all text content (names, positions, highlights, skills, etc.) into a single string.

**Input:**
```json
{
  "resume_data": { "basics": { "name": "Jane Doe" }, "work": [...] }
}
```

**Output:**
```json
{
  "text": "Jane Doe\njane@example.com\nAcme\nEngineer\nBuilt APIs\n...",
  "word_count": 245
}
```

### 7. `render_cover_letter`

Renders a Markdown cover letter to a formatted PDF with matching typography to the basic resume template.

**Input:**
```json
{
  "content": "Dear Hiring Manager,\n\nI am writing to express...\n\nBest regards,\nJane Doe",
  "output_path": "/path/to/cover_letter.pdf",
  "options": { "margin": "0.8in", "font_size": "11pt" }
}
```

**Output:**
```json
{
  "saved_to": "/path/to/cover_letter.pdf",
  "metadata": { "page_count": 1, "file_size_bytes": 32000, "compilation_time_ms": 1200.5 }
}
```

### 8. `compare_templates`

Renders the same resume with multiple templates at once for comparison.

**Input:**
```json
{
  "resume_data": { "basics": { "name": "Jane Doe" }, "work": [...] },
  "template_names": ["basic", "two-column", "colorbox"],
  "output_dir": "/path/to/comparisons/"
}
```

**Output:**
```json
{
  "results": [
    { "template": "basic", "saved_to": "/path/to/comparisons/resume_basic.pdf", "metadata": {...} },
    { "template": "two-column", "saved_to": "/path/to/comparisons/resume_two_column.pdf", "metadata": {...} },
    { "template": "colorbox", "saved_to": "/path/to/comparisons/resume_colorbox.pdf", "metadata": {...} }
  ]
}
```

## Options (basic template)

| Option | Type | Default | Description |
|--------|------|---------|-------------|
| `margin` | string | `"0.8in"` | Page margins (e.g. `"0.6in"`, `"0.75in"`) |
| `font_size` | string | `"11pt"` | Base font size (e.g. `"10pt"`, `"12pt"`) |
| `sections` | array | `["education", "work", "skills", "projects", "awards"]` | Section order and inclusion. Available: `profile`, `education`, `work`, `skills`, `projects`, `awards` |
| `dry_run` | boolean | `false` | Return LaTeX source without compiling |

## Templates

### Works out-of-the-box (standard TeX packages only)

| Template | Engine | Description |
|----------|--------|-------------|
| **basic** | pdflatex | Clean single-column article layout. Centered small-caps name, hrule section dividers, serif font. |
| **two-column** | pdflatex | 0.25/0.75 minipage split. Skills in left column, experience in right. |
| **moderncv** | pdflatex | ModernCV classic style with blue accent. Requires `moderncv` package (included in most TeX distributions). |
| **colorbox** | pdflatex | Black date badges with white text, lmodern body, Helvetica headings. |

### Requires external .cls files

| Template | Engine | Required files | Source |
|----------|--------|---------------|--------|
| **awesome-cv** | xelatex | awesome-cv.cls | [github.com/posquit0/Awesome-CV](https://github.com/posquit0/Awesome-CV) |
| **deedy** | xelatex | deedy-resume-openfont.cls | [github.com/deedy/Deedy-Resume](https://github.com/deedy/Deedy-Resume) |
| **helvetica** | xelatex | res.cls, helvetica.sty | CTAN / TeX distributions |
| **minimal** | xelatex | Crimson Text + Montserrat fonts | System fonts or [Google Fonts](https://fonts.google.com/) |
| **mcdowell** | xelatex | mcdowellcv.cls | [github.com/dnl-blkv/mcdowell-cv](https://github.com/dnl-blkv/mcdowell-cv) |

To use templates requiring external .cls files, download the .cls and place it either:
- In the same directory as the generated .tex file (the compiler uses a temp directory, so this means installing to your TeX distribution), or
- In your local texmf tree: `~/Library/texmf/tex/latex/` (macOS) or `~/texmf/tex/latex/` (Linux)

## JSON Resume Format

The server accepts data following the [JSON Resume](https://jsonresume.org/) schema v1.0.0. All fields are optional. Supported sections:

- **basics**: name, label, email, phone, url, summary, location, profiles
- **work[]**: name, position, url, startDate, endDate, summary, highlights[], location
- **education[]**: institution, url, area, studyType, startDate, endDate, score, location
- **skills[]**: name, level, keywords[]
- **projects[]**: name, description, highlights[], keywords[], startDate, endDate, url
- **awards[]**: title, date, awarder, summary

Dates should be ISO format: `YYYY-MM-DD`, `YYYY-MM`, or `YYYY`.

## PDF Metadata

Generated PDFs automatically include metadata extracted from the resume:
- **Title**: `{name} Resume`
- **Author**: `{name}`
- **Subject**: `{email}` (used as job title in this workflow)

Requires the `pypdf` package (included in requirements.txt).

## Troubleshooting

### "LaTeX engine 'pdflatex' not found"
Install TeX Live or MacTeX:
- macOS: `brew install --cask mactex` or download from [tug.org/mactex](https://tug.org/mactex/)
- Linux: `sudo apt install texlive-full` or `sudo apt install texlive-xetex texlive-latex-extra`

### Compilation errors with xelatex templates
Most xelatex templates require specific .cls files or fonts. Use `get_template_source` to get the .tex source, then check the compilation log for missing files.

### Missing fonts (xelatex templates)
xelatex templates may reference system fonts like Crimson Text, Montserrat, Roboto, etc. Install these from Google Fonts or your system's font manager.

### "Undefined control sequence" errors
This usually means a required .cls or .sty file is missing. Check which template you are using and install the required files from the sources listed above.
