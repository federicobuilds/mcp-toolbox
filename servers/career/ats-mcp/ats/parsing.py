"""Document loading and resume structure parsing.

Loads .pdf / .docx / .txt / .md / .json (JSON Resume) files, captures
formatting metadata where the format allows it, and parses resume text into
sections, contact info, bullets, and date evidence.
"""

import json
import os
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date

from docx import Document
from pypdf import PdfReader

from ats.taxonomy import SECTION_HEADINGS
from ats.textutils import detect_date_formats, find_date_ranges, total_experience_years

MAX_TEXT_CHARS = 60_000

STANDARD_BULLETS = {"•", "-", "*", "\u2013", "\u2014", "\u00b7"}
EXOTIC_BULLET_RE = re.compile(r"^[\s]*([\u25a0-\u25ff\u2190-\u21ff\u2600-\u27bf\u2b00-\u2bff\ue000-\uf8ff])")
EMOJI_RE = re.compile(
    "[\U0001F300-\U0001FAFF\U00002700-\U000027BF\U0001F000-\U0001F02F\U00002600-\U000026FF]"
)

EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
PHONE_RE = re.compile(r"(?:\+?\d{1,3}[\s.-]?)?\(?\d{3}\)?[\s.-]?\d{3}[\s.-]?\d{4}")
LINKEDIN_RE = re.compile(r"linkedin\.com/in/[\w\-%]+", re.IGNORECASE)
URL_RE = re.compile(r"(?:https?://|www\.)[\w\-./%?=#&]+", re.IGNORECASE)
LOCATION_RE = re.compile(
    r"\b[A-Z][a-zA-Z\u00c0-\u00ff]+(?:\s[A-Z][a-zA-Z\u00c0-\u00ff]+)?,\s*(?:[A-Z]{2}|[A-Z][a-zA-Z\u00c0-\u00ff]+)\b"
)


@dataclass
class DocumentMeta:
    """Facts about the source file that affect ATS parseability."""
    file_ext: str = ""
    file_name: str = ""
    source_format: str = "text"          # text | pdf | docx | json_resume
    table_count: int = 0
    image_count: int = 0
    header_footer_text: str = ""
    pages: int = 0
    extraction_ok: bool = True
    extraction_notes: list[str] = field(default_factory=list)


@dataclass
class ParsedResume:
    text: str
    lines: list[str]
    meta: DocumentMeta
    sections_found: dict[str, str]        # canonical section -> matched heading line
    contact: dict[str, str | None]
    bullets: list[str]
    word_count: int
    date_formats: dict[str, int]
    experience_years: float


# ─────────────────────────────────────────────────────────────────────────────
# Loading
# ─────────────────────────────────────────────────────────────────────────────

def _load_pdf(file_path: str, meta: DocumentMeta) -> str:
    reader = PdfReader(file_path)
    meta.pages = len(reader.pages)
    parts = []
    for page in reader.pages:
        parts.append(page.extract_text() or "")
        try:
            if page.images:
                meta.image_count += len(page.images)
        except Exception:
            pass
    text = "\n".join(parts)
    if len(text.strip()) < 200:
        meta.extraction_ok = False
        meta.extraction_notes.append(
            "Very little text could be extracted from this PDF. It may be image-based "
            "or use a non-embedded font; most ATS parsers will fail on it."
        )
    if text.count("\ufffd") > 3:
        meta.extraction_notes.append(
            "PDF text contains replacement characters, a sign of font encoding issues "
            "that can corrupt ATS parsing."
        )
    return text


def _load_docx(file_path: str, meta: DocumentMeta) -> str:
    doc = Document(file_path)
    meta.table_count = len(doc.tables)
    try:
        meta.image_count = len(doc.inline_shapes)
    except Exception:
        pass
    parts = [p.text for p in doc.paragraphs]
    for table in doc.tables:
        for row in table.rows:
            parts.append(" | ".join(cell.text for cell in row.cells))
    header_parts = []
    for section in doc.sections:
        for p in list(section.header.paragraphs) + list(section.footer.paragraphs):
            if p.text.strip():
                header_parts.append(p.text.strip())
    meta.header_footer_text = " ".join(header_parts)
    return "\n".join(parts)


def json_resume_to_text(data: dict) -> str:
    """Flatten a JSON Resume (jsonresume.org schema) into ATS-style plain text.

    Standard section headings and contact lines are emitted so that
    searchability checks evaluate the JSON content, not the container format.
    """
    parts = []
    basics = data.get("basics", {})
    if basics.get("name"):
        parts.append(basics["name"])
    if basics.get("label"):
        parts.append(basics["label"])
    contact_bits = [basics.get("email", ""), basics.get("phone", ""), basics.get("url", "")]
    loc = basics.get("location", {})
    if loc:
        contact_bits.append(", ".join(x for x in [loc.get("city", ""), loc.get("region", "")] if x))
    for profile in basics.get("profiles", []):
        if profile.get("url"):
            contact_bits.append(profile["url"])
    parts.append(" | ".join(b for b in contact_bits if b))
    if basics.get("summary"):
        parts.append("\nSUMMARY")
        parts.append(basics["summary"])

    if data.get("work"):
        parts.append("\nWORK EXPERIENCE")
        for job in data["work"]:
            company = job.get("company", job.get("name", ""))
            parts.append(f"{job.get('position', '')} | {company} | {job.get('location', '')}")
            start = job.get("startDate", "")
            end = job.get("endDate", "") or "Present"
            if start:
                parts.append(f"{start} - {end}")
            if job.get("summary"):
                parts.append(job["summary"])
            for h in job.get("highlights", []):
                parts.append(f"- {h}")

    if data.get("education"):
        parts.append("\nEDUCATION")
        for edu in data["education"]:
            parts.append(f"{edu.get('studyType', '')} {edu.get('area', '')} | {edu.get('institution', '')}")
            start = edu.get("startDate", "")
            end = edu.get("endDate", "")
            if start or end:
                parts.append(f"{start} - {end or 'Present'}")
            for c in edu.get("courses", []):
                parts.append(f"- {c}")

    if data.get("skills"):
        parts.append("\nSKILLS")
        for skill in data["skills"]:
            if isinstance(skill, dict):
                keywords = ", ".join(skill.get("keywords", []))
                parts.append(f"{skill.get('name', '')}: {keywords}" if keywords else skill.get("name", ""))
            elif isinstance(skill, str):
                parts.append(skill)

    if data.get("projects"):
        parts.append("\nPROJECTS")
        for proj in data["projects"]:
            parts.append(f"{proj.get('name', '')}: {proj.get('description', '')}")
            for h in proj.get("highlights", []):
                parts.append(f"- {h}")

    certs = data.get("certifications", data.get("certificates", []))
    if certs:
        parts.append("\nCERTIFICATIONS")
        for cert in certs:
            if isinstance(cert, dict):
                parts.append(cert.get("name", ""))
            elif isinstance(cert, str):
                parts.append(cert)

    for section_key, heading in [("languages", "LANGUAGES"), ("awards", "AWARDS"), ("volunteer", "VOLUNTEER")]:
        entries = data.get(section_key, [])
        if entries:
            parts.append(f"\n{heading}")
            for entry in entries:
                if isinstance(entry, dict):
                    parts.append(" ".join(str(v) for v in entry.values() if isinstance(v, str)))
                elif isinstance(entry, str):
                    parts.append(entry)

    return "\n".join(p for p in parts if p is not None and str(p).strip() != "")


def load_document(file_path: str) -> tuple[str, DocumentMeta]:
    """Read any supported document. Returns (text, meta)."""
    ext = os.path.splitext(file_path)[1].lower()
    meta = DocumentMeta(
        file_ext=ext,
        file_name=os.path.basename(file_path),
    )

    if ext == ".json":
        with open(file_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict) and ("basics" in data or "work" in data or "skills" in data):
            meta.source_format = "json_resume"
            text = json_resume_to_text(data)
        else:
            meta.source_format = "text"
            text = json.dumps(data, indent=2)
    elif ext == ".pdf":
        meta.source_format = "pdf"
        text = _load_pdf(file_path, meta)
    elif ext == ".docx":
        meta.source_format = "docx"
        text = _load_docx(file_path, meta)
    else:
        meta.source_format = "text"
        with open(file_path, "r", encoding="utf-8") as f:
            text = f.read()

    return text[:MAX_TEXT_CHARS], meta


# ─────────────────────────────────────────────────────────────────────────────
# Structure parsing
# ─────────────────────────────────────────────────────────────────────────────

def _detect_sections(lines: list[str]) -> dict[str, str]:
    found = {}
    for line in lines:
        stripped = line.strip().strip(":").strip()
        if not stripped or len(stripped) > 45:
            continue
        normalized = re.sub(r"\s+", " ", stripped.lower())
        normalized = unicodedata.normalize("NFKD", normalized)
        normalized_ascii = "".join(c for c in normalized if not unicodedata.combining(c))
        for canonical, variants in SECTION_HEADINGS.items():
            if canonical in found:
                continue
            for variant in variants:
                variant_ascii = "".join(
                    c for c in unicodedata.normalize("NFKD", variant) if not unicodedata.combining(c)
                )
                if normalized == variant or normalized_ascii == variant_ascii:
                    found[canonical] = stripped
                    break
    return found


def _detect_contact(text: str) -> dict[str, str | None]:
    email = EMAIL_RE.search(text)
    linkedin = LINKEDIN_RE.search(text)
    phone = None
    for candidate in PHONE_RE.finditer(text):
        snippet = candidate.group(0)
        digits = re.sub(r"\D", "", snippet)
        if 10 <= len(digits) <= 13:
            phone = snippet.strip()
            break
    location = LOCATION_RE.search(text[:600])
    urls = [u for u in URL_RE.findall(text) if "linkedin.com" not in u.lower()]
    return {
        "email": email.group(0) if email else None,
        "phone": phone,
        "linkedin": linkedin.group(0) if linkedin else None,
        "location": location.group(0) if location else None,
        "website": urls[0] if urls else None,
    }


def _extract_bullets(lines: list[str]) -> list[str]:
    bullets = []
    for line in lines:
        stripped = line.strip()
        if len(stripped) < 8:
            continue
        if stripped[0] in STANDARD_BULLETS or EXOTIC_BULLET_RE.match(stripped):
            bullets.append(stripped.lstrip("".join(STANDARD_BULLETS)).strip())
    return bullets


def parse_resume(text: str, meta: DocumentMeta) -> ParsedResume:
    lines = text.splitlines()
    today = date.today()
    now = (today.year, today.month)
    ranges = find_date_ranges(text, now)
    return ParsedResume(
        text=text,
        lines=lines,
        meta=meta,
        sections_found=_detect_sections(lines),
        contact=_detect_contact(text),
        bullets=_extract_bullets(lines),
        word_count=len(re.findall(r"\b\w+\b", text)),
        date_formats=detect_date_formats(text),
        experience_years=total_experience_years(ranges),
    )


def parse_resume_from_text(text: str) -> ParsedResume:
    return parse_resume(text[:MAX_TEXT_CHARS], DocumentMeta(source_format="text"))


def parse_resume_from_file(file_path: str) -> ParsedResume:
    text, meta = load_document(file_path)
    return parse_resume(text, meta)
