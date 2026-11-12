"""Resumake MCP Server -- JSON Resume to PDF conversion."""

import asyncio
import base64
import json
import logging
import sys
import os
import re as _re
import subprocess

# Ensure the server directory is on sys.path for imports
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from mcp.server import Server
from mcp.types import Tool, TextContent
import mcp.server.stdio

from templates import TEMPLATES
from compiler import compile_latex
from validator import validate_resume

server = Server("resumake")
logger = logging.getLogger("resumake")

TEMPLATE_NAMES = list(TEMPLATES.keys())

RESUME_DATA_DESC = (
    "A JSON Resume object following the jsonresume.org schema. "
    "All top-level keys are optional. Supported keys:\n"
    "- basics: {name, email, phone, url, location: {address, city, region, postalCode, countryCode}, profiles: [{network, url, username}]}\n"
    "- work: [{name, position, url, startDate, endDate, summary, highlights: [string], location}]\n"
    "- education: [{institution, url, area, studyType, startDate, endDate, score, location}]\n"
    "- skills: [{name, level, keywords: [string]}]\n"
    "- projects: [{name, description, highlights: [string], keywords: [string], startDate, endDate, url, entity, type}]\n"
    "- awards: [{title, date, awarder, summary}]\n\n"
    "Dates are plain strings (e.g. '2020-01', '2023', 'Jan 2020'). They are inserted as-is into the PDF.\n"
    "All text is automatically LaTeX-escaped. Do NOT pre-escape special characters.\n\n"
    "MINIMAL EXAMPLE:\n"
    '{"basics": {"name": "Jane Smith", "email": "jane@example.com"}, '
    '"work": [{"name": "Acme", "position": "Engineer", "startDate": "2020", "endDate": "2023", '
    '"highlights": ["Built APIs", "Led team of 5"]}]}'
)

RESUME_FILE_DESC = (
    "ALTERNATIVE to resume_data: absolute path to a JSON file containing the resume data. "
    "The file must contain a valid JSON object in the JSON Resume format. "
    "If both resume_data and resume_file are provided, resume_file takes precedence. "
    "Use this to avoid passing large JSON objects inline. "
    "Example: '/absolute/path/to/resume.json'"
)

TEMPLATE_NAME_DESC = (
    "Which resume template to use. RECOMMENDED for reliability: 'basic', 'two-column', or 'colorbox' "
    "(these use pdflatex and work with any standard TeX installation). "
    "Other templates require external .cls files or fonts that may not be installed.\n\n"
    "Available templates:\n"
    "- basic: Clean single-column, Computer Modern font, section rules. pdflatex. WORKS OUT OF THE BOX.\n"
    "- awesome-cv: Modern colored bars, Roboto/FontAwesome. xelatex. NEEDS awesome-cv.cls.\n"
    "- two-column: Compact two-column minipage layout. pdflatex. WORKS OUT OF THE BOX.\n"
    "- deedy: Two-column Raleway font. xelatex. NEEDS deedy-resume-openfont.cls.\n"
    "- helvetica: Classic academic with left-aligned labels. xelatex. NEEDS res.cls.\n"
    "- minimal: Elegant Crimson/Montserrat golden-ratio. xelatex. NEEDS custom fonts.\n"
    "- moderncv: Classic ModernCV blue theme. pdflatex. NEEDS moderncv LaTeX package.\n"
    "- mcdowell: Clean Times New Roman. xelatex. NEEDS mcdowellcv.cls.\n"
    "- colorbox: Black date boxes, Helvetica headings. pdflatex. WORKS OUT OF THE BOX."
)

OPTIONS_DESC = (
    "Optional customization object. Supported keys:\n"
    "- margin: string like '0.6in' or '0.75in'. Default: '0.8in'. Controls page margins.\n"
    "- font_size: string like '10pt' or '11pt'. Default: '11pt'. Controls base font size.\n"
    "- sections: array of section names controlling order and inclusion. "
    "Default: ['education', 'work', 'skills', 'projects', 'awards']. "
    "Available sections: 'profile', 'education', 'work', 'skills', 'projects', 'awards'.\n"
    "- dry_run: boolean. If true, returns LaTeX source and estimated line count without compiling."
)

GENERATE_SCHEMA = {
    "type": "object",
    "properties": {
        "resume_data": {
            "type": "object",
            "description": RESUME_DATA_DESC,
        },
        "resume_file": {
            "type": "string",
            "description": RESUME_FILE_DESC,
        },
        "template_name": {
            "type": "string",
            "enum": TEMPLATE_NAMES,
            "description": TEMPLATE_NAME_DESC,
        },
        "output_path": {
            "type": "string",
            "description": (
                "Optional: absolute file path where the generated PDF should be saved. "
                "If provided, the PDF is written to this path and the response includes "
                "the path instead of the full base64 content (much smaller response). "
                "Parent directories must exist. "
                "Example: '/absolute/path/to/applications/resume.pdf'"
            ),
        },
        "options": {
            "type": "object",
            "description": OPTIONS_DESC,
            "properties": {
                "margin": {"type": "string"},
                "font_size": {"type": "string"},
                "sections": {"type": "array", "items": {"type": "string"}},
                "dry_run": {"type": "boolean"},
            },
            "additionalProperties": True,
        },
    },
    "required": ["template_name"],
}

VALIDATE_SCHEMA = {
    "type": "object",
    "properties": {
        "resume_data": {
            "type": "object",
            "description": (
                "A JSON Resume object to validate against the schema. "
                "Returns {valid: true/false, errors: [...], warnings: [...]}. "
                "Validation is lenient: unknown fields produce warnings, not errors. "
                "Only structural issues (wrong types) produce errors."
            ),
        },
        "resume_file": {
            "type": "string",
            "description": RESUME_FILE_DESC,
        },
    },
    "required": [],
}

SOURCE_SCHEMA = {
    "type": "object",
    "properties": {
        "resume_data": {
            "type": "object",
            "description": (
                "A JSON Resume object (same format as generate_resume). "
                "The LaTeX source will be generated but NOT compiled."
            ),
        },
        "resume_file": {
            "type": "string",
            "description": RESUME_FILE_DESC,
        },
        "template_name": {
            "type": "string",
            "enum": TEMPLATE_NAMES,
            "description": (
                "Template to generate LaTeX source for. Same options as generate_resume. "
                "Use this tool to inspect or debug the generated LaTeX before compiling."
            ),
        },
    },
    "required": ["template_name"],
}

FLATTEN_SCHEMA = {
    "type": "object",
    "properties": {
        "resume_data": {
            "type": "object",
            "description": "JSON Resume object to flatten to plain text.",
        },
        "resume_file": {
            "type": "string",
            "description": "Path to JSON file (alternative to resume_data).",
        },
    },
}

PREVIEW_SCHEMA = {
    "type": "object",
    "properties": {
        "file_path": {
            "type": "string",
            "description": "Absolute path to the PDF file to open.",
        },
    },
    "required": ["file_path"],
}

COVER_LETTER_SCHEMA = {
    "type": "object",
    "properties": {
        "content": {
            "type": "string",
            "description": "Cover letter text in Markdown format.",
        },
        "content_file": {
            "type": "string",
            "description": "Path to .md file (alternative to content).",
        },
        "output_path": {
            "type": "string",
            "description": "Where to save the PDF.",
        },
        "options": {
            "type": "object",
            "properties": {
                "margin": {"type": "string"},
                "font_size": {"type": "string"},
            },
        },
    },
    "required": ["output_path"],
}

COMPARE_SCHEMA = {
    "type": "object",
    "properties": {
        "resume_data": {
            "type": "object",
            "description": "JSON Resume object.",
        },
        "resume_file": {
            "type": "string",
            "description": "Path to JSON file (alternative to resume_data).",
        },
        "template_names": {
            "type": "array",
            "items": {"type": "string"},
            "description": "List of template names to render. Default: ['basic', 'two-column', 'colorbox'].",
        },
        "output_dir": {
            "type": "string",
            "description": "Directory to save PDFs. Each file named: resume_TEMPLATENAME.pdf.",
        },
    },
    "required": ["output_dir"],
}


def _resolve_resume_data(args: dict) -> tuple[dict | None, str | None]:
    """Resolve resume data from either resume_data or resume_file.
    
    Returns (resume_data_dict, error_message).
    If error_message is not None, resume_data_dict is None.
    """
    resume_file = args.get("resume_file")
    if resume_file:
        try:
            with open(resume_file, "r", encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, dict):
                return None, f"File {resume_file} does not contain a JSON object (got {type(data).__name__})"
            return data, None
        except FileNotFoundError:
            return None, f"File not found: {resume_file}"
        except json.JSONDecodeError as e:
            return None, f"Invalid JSON in {resume_file}: {e}"
        except Exception as e:
            return None, f"Error reading {resume_file}: {e}"
    
    resume_data = args.get("resume_data")
    if resume_data:
        return resume_data, None
    
    return None, "Either resume_data (JSON object) or resume_file (path to JSON file) must be provided"


def _compute_section_stats(resume_data: dict) -> dict:
    """Compute section stats for page overflow diagnostics."""
    work = resume_data.get("work", []) or []
    total_highlights = sum(len(w.get("highlights", []) or []) for w in work)
    return {
        "work_entries": len(work),
        "total_work_highlights": total_highlights,
        "education_entries": len(resume_data.get("education", []) or []),
        "project_entries": len(resume_data.get("projects", []) or []),
        "award_entries": len(resume_data.get("awards", []) or []),
    }


def _extract_metadata(resume_data: dict) -> dict:
    """Extract PDF metadata from resume basics."""
    metadata = {}
    basics = resume_data.get("basics", {})
    if basics.get("name"):
        metadata["title"] = basics["name"] + " Resume"
        metadata["author"] = basics["name"]
    if basics.get("email"):
        metadata["subject"] = basics["email"]
    return metadata


def _flatten_resume(resume_data: dict) -> dict:
    """Flatten a JSON Resume to plain text."""
    lines = []
    basics = resume_data.get("basics", {})
    if basics.get("name"):
        lines.append(basics["name"])
    if basics.get("email"):
        lines.append(basics["email"])
    if basics.get("summary"):
        lines.append(basics["summary"])

    for w in resume_data.get("work", []) or []:
        if w.get("name"):
            lines.append(w["name"])
        if w.get("position"):
            lines.append(w["position"])
        for h in w.get("highlights", []) or []:
            lines.append(h)

    for e in resume_data.get("education", []) or []:
        if e.get("institution"):
            lines.append(e["institution"])
        if e.get("area"):
            lines.append(e["area"])
        if e.get("studyType"):
            lines.append(e["studyType"])
        if e.get("score"):
            lines.append(e["score"])

    for p in resume_data.get("projects", []) or []:
        if p.get("name"):
            lines.append(p["name"])
        if p.get("description"):
            lines.append(p["description"])
        for k in p.get("keywords", []) or []:
            lines.append(k)

    for a in resume_data.get("awards", []) or []:
        if a.get("title"):
            lines.append(a["title"])
        if a.get("awarder"):
            lines.append(a["awarder"])
        if a.get("summary"):
            lines.append(a["summary"])

    for s in resume_data.get("skills", []) or []:
        if s.get("name"):
            lines.append(s["name"])
        for k in s.get("keywords", []) or []:
            lines.append(k)

    text = "\n".join(lines)
    word_count = len(text.split())
    return {"text": text, "word_count": word_count}


def _markdown_to_latex(md: str) -> str:
    """Simple Markdown to LaTeX conversion for cover letters."""
    # Bold
    text = _re.sub(r'\*\*(.+?)\*\*', r'\\textbf{\1}', md)
    # Italic
    text = _re.sub(r'\*(.+?)\*', r'\\textit{\1}', text)
    # Split into paragraphs
    paragraphs = _re.split(r'\n\s*\n', text.strip())
    latex_parts = []
    for para in paragraphs:
        # Join lines within a paragraph
        para = para.strip().replace('\n', ' \\\\\n')
        latex_parts.append(para)
    return "\n\n".join(latex_parts)


@server.list_tools()
async def list_tools():
    return [
        Tool(
            name="generate_resume",
            description=(
                "Generate a professionally formatted PDF resume from structured JSON Resume data. "
                "Accepts a JSON Resume object (jsonresume.org schema) and a template name, then compiles "
                "LaTeX to PDF server-side using pdflatex or xelatex.\n\n"
                "RETURNS a JSON object with:\n"
                "- pdf_base64: the complete PDF file as a base64-encoded string. To save it, decode with base64 and write to a .pdf file.\n"
                "- metadata: {page_count, file_size_bytes, template_used, engine, compilation_time_ms}\n\n"
                "ON ERROR returns: {error: string, log: string (LaTeX compilation log), tex_source: string}\n\n"
                "PAGE OVERFLOW: If the result is more than 1 page, the response includes section_stats "
                "(work_entries, total_work_highlights, education_entries, project_entries, award_entries) "
                "to help decide what to cut.\n\n"
                "DRY RUN: Set options.dry_run=true to get LaTeX source and estimated line count without compiling.\n\n"
                "IMPORTANT NOTES:\n"
                "- Use template 'basic', 'two-column', or 'colorbox' for guaranteed compilation (no extra dependencies).\n"
                "- All user text is auto-escaped for LaTeX. Do NOT escape special characters yourself.\n"
                "- Empty/missing sections are silently omitted from the PDF.\n"
                "- The pdf_base64 string can be very large (50-200KB). To save it to disk, use the filesystem MCP or write_to_file.\n\n"
                "WORKFLOW (file-based, PREFERRED):\n"
                "1) Write resume JSON to a .json file using filesystem tools.\n"
                "2) Call generate_resume with resume_file='/path/to/resume.json' and output_path='/path/to/output.pdf'.\n"
                "3) Response will contain {saved_to, metadata} -- no base64 handling needed.\n\n"
                "WORKFLOW (inline):\n"
                "1) Build the resume_data object from user info.\n"
                "2) Call generate_resume with resume_data={...}.\n"
                "3) Decode pdf_base64 and save to a .pdf file.\n"
                "4) Report metadata to user."
            ),
            inputSchema=GENERATE_SCHEMA,
        ),
        Tool(
            name="list_templates",
            description=(
                "List all 9 available resume templates with their names, visual descriptions, "
                "LaTeX engine requirements, and whether they work out-of-the-box. "
                "Call this first if the user wants to choose a template style. "
                "No parameters required.\n\n"
                "RETURNS: {templates: [{name, description, engine, preview_description}]}"
            ),
            inputSchema={"type": "object", "properties": {}},
        ),
        Tool(
            name="validate_resume",
            description=(
                "Validate a JSON Resume object against the JSON Resume schema without generating a PDF. "
                "Use this to check for structural errors before calling generate_resume.\n\n"
                "RETURNS: {valid: boolean, errors: [string], warnings: [string]}\n"
                "- errors: structural problems (wrong types, missing required fields)\n"
                "- warnings: unknown fields that are not in the schema (informational only)\n"
                "Validation is lenient: unknown fields do NOT cause validation failure."
            ),
            inputSchema=VALIDATE_SCHEMA,
        ),
        Tool(
            name="get_template_source",
            description=(
                "Generate the LaTeX (.tex) source code for a resume WITHOUT compiling it to PDF. "
                "Use this for debugging compilation errors, inspecting the generated LaTeX, "
                "or when the user wants the .tex file itself.\n\n"
                "RETURNS: {tex_source: string, engine: string, template_name: string}\n"
                "The tex_source is a complete LaTeX document that can be compiled with the specified engine."
            ),
            inputSchema=SOURCE_SCHEMA,
        ),
        Tool(
            name="preview_pdf",
            description=(
                "Open a PDF file in the system's default viewer (Preview.app on macOS). "
                "Use after generate_resume to show the result to the user.\n\n"
                "RETURNS: {opened: string} with the file path that was opened."
            ),
            inputSchema=PREVIEW_SCHEMA,
        ),
        Tool(
            name="flatten_resume",
            description=(
                "Convert a JSON Resume to plain text by concatenating all text content. "
                "Returns a single string with all highlights, descriptions, education details, "
                "skills, etc. Use this output as input to JobApply > calculate_ats_score.\n\n"
                "RETURNS: {text: string, word_count: int}"
            ),
            inputSchema=FLATTEN_SCHEMA,
        ),
        Tool(
            name="render_cover_letter",
            description=(
                "Render a Markdown cover letter to a formatted PDF. Uses LaTeX with matching "
                "typography to the basic resume template (article class, Computer Modern font). "
                "Supports bold and italic via Markdown syntax. Paragraphs separated by blank lines.\n\n"
                "RETURNS: {saved_to: string, metadata: {page_count, file_size_bytes, compilation_time_ms}}"
            ),
            inputSchema=COVER_LETTER_SCHEMA,
        ),
        Tool(
            name="compare_templates",
            description=(
                "Render the same resume with multiple templates at once. Saves each PDF to "
                "output_dir with template name suffix. Use to let the user compare layouts.\n\n"
                "RETURNS: {results: [{template, saved_to, metadata} or {template, error}]}"
            ),
            inputSchema=COMPARE_SCHEMA,
        ),
    ]


@server.call_tool()
async def call_tool(name: str, arguments: dict):
    if name == "generate_resume":
        return await _generate_resume(arguments)
    elif name == "list_templates":
        return _list_templates()
    elif name == "validate_resume":
        return _validate_resume(arguments)
    elif name == "get_template_source":
        return _get_template_source(arguments)
    elif name == "preview_pdf":
        return _preview_pdf(arguments)
    elif name == "flatten_resume":
        return _flatten_resume_tool(arguments)
    elif name == "render_cover_letter":
        return await _render_cover_letter(arguments)
    elif name == "compare_templates":
        return await _compare_templates(arguments)
    else:
        return [TextContent(type="text", text=json.dumps({"error": f"Unknown tool: {name}"}))]


async def _generate_resume(args: dict):
    resume_data, err = _resolve_resume_data(args)
    if err:
        return [TextContent(type="text", text=json.dumps({"error": err}))]
    template_name = args.get("template_name", "basic")
    options = args.get("options", {})
    output_path = args.get("output_path")

    if template_name not in TEMPLATES:
        return [TextContent(type="text", text=json.dumps({
            "error": f"Unknown template: {template_name}. Available: {TEMPLATE_NAMES}"
        }))]

    # Validate
    validation = validate_resume(resume_data)
    if not validation["valid"]:
        return [TextContent(type="text", text=json.dumps({
            "error": "Validation failed",
            "validation_errors": validation["errors"],
            "warnings": validation["warnings"],
        }))]

    # Generate LaTeX
    tpl = TEMPLATES[template_name]
    try:
        tex_source = tpl["generate"](resume_data, options)
    except Exception as e:
        return [TextContent(type="text", text=json.dumps({
            "error": f"LaTeX generation failed: {str(e)}"
        }))]

    # Dry run mode
    if options.get("dry_run"):
        line_count = tex_source.count("\n") + 1
        return [TextContent(type="text", text=json.dumps({
            "tex_source": tex_source,
            "estimated_lines": line_count,
            "dry_run": True,
        }))]

    # Extract metadata for PDF injection
    metadata = _extract_metadata(resume_data)

    # Compile
    engine = tpl["engine"]
    result = await compile_latex(tex_source, engine, metadata=metadata)

    if "error" in result:
        return [TextContent(type="text", text=json.dumps({
            "error": result["error"],
            "log": result.get("log", ""),
            "tex_source": tex_source,
        }))]

    resp_metadata = {
        "page_count": result["page_count"],
        "file_size_bytes": result["file_size"],
        "template_used": template_name,
        "engine": engine,
        "compilation_time_ms": result["compilation_time_ms"],
    }

    # Add section stats if page overflow
    if result["page_count"] > 1:
        resp_metadata["section_stats"] = _compute_section_stats(resume_data)

    if output_path:
        try:
            with open(output_path, "wb") as f:
                f.write(result["pdf_bytes"])
            return [TextContent(type="text", text=json.dumps({
                "saved_to": output_path,
                "metadata": resp_metadata,
            }))]
        except Exception as e:
            return [TextContent(type="text", text=json.dumps({
                "error": f"PDF compiled successfully but failed to save to {output_path}: {e}",
                "metadata": resp_metadata,
            }))]

    pdf_b64 = base64.b64encode(result["pdf_bytes"]).decode("ascii")
    return [TextContent(type="text", text=json.dumps({
        "pdf_base64": pdf_b64,
        "metadata": resp_metadata,
    }))]


def _list_templates():
    templates = []
    for name, info in TEMPLATES.items():
        templates.append({
            "name": name,
            "description": info["description"],
            "engine": info["engine"],
            "preview_description": info["preview"],
        })
    return [TextContent(type="text", text=json.dumps({"templates": templates}))]


def _validate_resume(args: dict):
    resume_data, err = _resolve_resume_data(args)
    if err:
        return [TextContent(type="text", text=json.dumps({"error": err}))]
    result = validate_resume(resume_data)
    return [TextContent(type="text", text=json.dumps(result))]


def _get_template_source(args: dict):
    resume_data, err = _resolve_resume_data(args)
    if err:
        return [TextContent(type="text", text=json.dumps({"error": err}))]
    template_name = args.get("template_name", "basic")

    if template_name not in TEMPLATES:
        return [TextContent(type="text", text=json.dumps({
            "error": f"Unknown template: {template_name}. Available: {TEMPLATE_NAMES}"
        }))]

    tpl = TEMPLATES[template_name]
    try:
        tex_source = tpl["generate"](resume_data)
    except Exception as e:
        return [TextContent(type="text", text=json.dumps({
            "error": f"LaTeX generation failed: {str(e)}"
        }))]

    return [TextContent(type="text", text=json.dumps({
        "tex_source": tex_source,
        "engine": tpl["engine"],
        "template_name": template_name,
    }))]


def _preview_pdf(args: dict):
    path = args.get("file_path", "")
    if not os.path.exists(path):
        return [TextContent(type="text", text=json.dumps({"error": f"File not found: {path}"}))]
    subprocess.Popen(["open", path])
    return [TextContent(type="text", text=json.dumps({"opened": path}))]


def _flatten_resume_tool(args: dict):
    resume_data, err = _resolve_resume_data(args)
    if err:
        return [TextContent(type="text", text=json.dumps({"error": err}))]
    result = _flatten_resume(resume_data)
    return [TextContent(type="text", text=json.dumps(result))]


async def _render_cover_letter(args: dict):
    content = args.get("content", "")
    content_file = args.get("content_file")
    output_path = args.get("output_path", "")
    options = args.get("options", {})

    if content_file:
        try:
            with open(content_file, "r", encoding="utf-8") as f:
                content = f.read()
        except Exception as e:
            return [TextContent(type="text", text=json.dumps({"error": f"Error reading {content_file}: {e}"}))]

    if not content:
        return [TextContent(type="text", text=json.dumps({"error": "Either content or content_file must be provided"}))]

    margin = options.get("margin", "0.8in")
    font_size = options.get("font_size", "11pt")

    latex_body = _markdown_to_latex(content)

    tex_source = rf"""\documentclass[{font_size}]{{article}}
\usepackage[utf8]{{inputenc}}
\usepackage[T1]{{fontenc}}
\usepackage{{geometry}}
\geometry{{letterpaper, margin={margin}}}
\usepackage[hidelinks]{{hyperref}}

\pagestyle{{empty}}
\setlength{{\parindent}}{{0pt}}
\setlength{{\parskip}}{{10pt}}

\begin{{document}}

{latex_body}

\end{{document}}
"""

    result = await compile_latex(tex_source, "pdflatex")

    if "error" in result:
        return [TextContent(type="text", text=json.dumps({
            "error": result["error"],
            "log": result.get("log", ""),
            "tex_source": tex_source,
        }))]

    try:
        with open(output_path, "wb") as f:
            f.write(result["pdf_bytes"])
        return [TextContent(type="text", text=json.dumps({
            "saved_to": output_path,
            "metadata": {
                "page_count": result["page_count"],
                "file_size_bytes": result["file_size"],
                "compilation_time_ms": result["compilation_time_ms"],
            },
        }))]
    except Exception as e:
        return [TextContent(type="text", text=json.dumps({
            "error": f"PDF compiled but failed to save: {e}",
        }))]


async def _compare_templates(args: dict):
    resume_data, err = _resolve_resume_data(args)
    if err:
        return [TextContent(type="text", text=json.dumps({"error": err}))]

    template_names = args.get("template_names", ["basic", "two-column", "colorbox"])
    output_dir = args.get("output_dir", "")

    if not os.path.isdir(output_dir):
        try:
            os.makedirs(output_dir, exist_ok=True)
        except Exception as e:
            return [TextContent(type="text", text=json.dumps({"error": f"Cannot create output_dir: {e}"}))]

    metadata = _extract_metadata(resume_data)
    results = []

    for tname in template_names:
        if tname not in TEMPLATES:
            results.append({"template": tname, "error": f"Unknown template: {tname}"})
            continue

        tpl = TEMPLATES[tname]
        try:
            tex_source = tpl["generate"](resume_data, {})
        except Exception as e:
            results.append({"template": tname, "error": f"LaTeX generation failed: {str(e)}"})
            continue

        result = await compile_latex(tex_source, tpl["engine"], metadata=metadata)

        if "error" in result:
            results.append({"template": tname, "error": result["error"]})
            continue

        safe_name = tname.replace("-", "_")
        pdf_path = os.path.join(output_dir, f"resume_{safe_name}.pdf")
        try:
            with open(pdf_path, "wb") as f:
                f.write(result["pdf_bytes"])
            results.append({
                "template": tname,
                "saved_to": pdf_path,
                "metadata": {
                    "page_count": result["page_count"],
                    "file_size_bytes": result["file_size"],
                    "compilation_time_ms": result["compilation_time_ms"],
                },
            })
        except Exception as e:
            results.append({"template": tname, "error": f"Failed to save: {e}"})

    return [TextContent(type="text", text=json.dumps({"results": results}))]


async def main():
    async with mcp.server.stdio.stdio_server() as (read, write):
        await server.run(read, write, server.create_initialization_options())


if __name__ == "__main__":
    asyncio.run(main())
