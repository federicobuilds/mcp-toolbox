"""Searchability, recruiter-tip, and formatting checks (Jobscan-style checklists).

Every check returns a dict: id, label, status (pass | warn | fail), finding, fix.
"""

import re

from ats.matching import title_match
from ats.parsing import EMOJI_RE, EXOTIC_BULLET_RE, ParsedResume
from ats.taxonomy import CERT_PATTERNS, CLICHES, DEGREE_PATTERNS, PERSONAL_PRONOUNS, SENIORITY_LEVELS
from ats.textutils import (
    QUANTIFIED_RE,
    count_occurrences,
    flesch_reading_ease,
    split_sentences,
    top_repeated_tokens,
)

_DEGREE_ORDER = ["associate", "bachelor", "master", "phd"]


def _check(check_id: str, label: str, status: str, finding: str, fix: str = "") -> dict:
    result = {"id": check_id, "label": label, "status": status, "finding": finding}
    if fix:
        result["fix"] = fix
    return result


# ─────────────────────────────────────────────────────────────────────────────
# Degrees / experience helpers
# ─────────────────────────────────────────────────────────────────────────────

def _degrees_in(text: str) -> set[str]:
    text_lower = text.lower()
    found = set()
    for degree, patterns in DEGREE_PATTERNS.items():
        for pattern in patterns:
            if re.search(pattern, text_lower):
                found.add(degree)
                break
    return found


_YEARS_RE = re.compile(
    r"(?P<ceiling>up to|no more than|max(?:imum)?(?: of)?|less than|fewer than)?\s*"
    r"(?P<low>\d{1,2})\s*(?:\+|plus)?\s*(?:(?:-|to|\u2013)\s*\d{1,2})?\s*\+?\s*(?:years?|yrs?|a\u00f1os)\b"
)


def required_years(jd_text: str) -> int | None:
    """Highest minimum-years figure stated in the JD.

    Ranges ("3-7 years") contribute their lower bound; ceiling phrases
    ("up to 12 years") are ignored.
    """
    values = []
    for m in _YEARS_RE.finditer(jd_text.lower()):
        if m.group("ceiling"):
            continue
        low = int(m.group("low"))
        if 0 < low <= 30:
            values.append(low)
    return max(values) if values else None


def _seniority_of(text: str) -> str | None:
    """Most frequent seniority cue; ties resolve to the lower level."""
    text_lower = text.lower()
    counts: dict[str, int] = {}
    for level, cues in SENIORITY_LEVELS:
        total = sum(count_occurrences(cue, text_lower) for cue in cues)
        if total:
            counts[level] = total
    if not counts:
        return None
    return max(counts, key=lambda lvl: counts[lvl])


# ─────────────────────────────────────────────────────────────────────────────
# Searchability
# ─────────────────────────────────────────────────────────────────────────────

def searchability_checks(resume: ParsedResume, jd_text: str, job_title: str) -> list[dict]:
    checks = []
    contact = resume.contact

    checks.append(_check(
        "contact_email", "Email address",
        "pass" if contact["email"] else "fail",
        f"Found: {contact['email']}" if contact["email"] else "No email address found.",
        "" if contact["email"] else "Add a professional email address near the top of the resume.",
    ))
    checks.append(_check(
        "contact_phone", "Phone number",
        "pass" if contact["phone"] else "fail",
        f"Found: {contact['phone']}" if contact["phone"] else "No phone number found.",
        "" if contact["phone"] else "Add a phone number so recruiters can reach you.",
    ))
    checks.append(_check(
        "contact_location", "Physical location",
        "pass" if contact["location"] else "warn",
        f"Found: {contact['location']}" if contact["location"] else "No city/state location detected near the top.",
        "" if contact["location"] else "Add 'City, State' (or 'City, Country'). Recruiters filter by location in the ATS.",
    ))
    checks.append(_check(
        "linkedin", "LinkedIn profile",
        "pass" if contact["linkedin"] else "warn",
        f"Found: {contact['linkedin']}" if contact["linkedin"] else "No LinkedIn URL found.",
        "" if contact["linkedin"] else "Add your LinkedIn URL. Most recruiters cross-check LinkedIn profiles.",
    ))

    for section, label, severity in [
        ("summary", "Summary section", "warn"),
        ("experience", "Work experience section", "fail"),
        ("education", "Education section", "fail"),
        ("skills", "Skills section", "warn"),
    ]:
        present = section in resume.sections_found
        checks.append(_check(
            f"section_{section}", label,
            "pass" if present else severity,
            f"Found heading: '{resume.sections_found[section]}'" if present
            else f"No standard {section} heading detected.",
            "" if present else
            f"Add a clearly labeled '{section.title()}' heading. ATS parsers map content by standard headings.",
        ))

    tm = title_match(job_title, resume.text)
    if tm["provided"]:
        if tm["exact"]:
            status, finding, fix = "pass", f"Exact job title '{tm['title']}' appears in the resume.", ""
        elif tm["partial"]:
            status = "warn"
            finding = f"Partial title match ({int(tm['coverage'] * 100)}% of title words present)."
            fix = f"Include the exact title '{tm['title']}' in your summary or headline. Recruiters search by job title."
        else:
            status = "fail"
            finding = f"The job title '{tm['title']}' does not appear in the resume."
            fix = f"Add '{tm['title']}' to your summary or a headline line."
        checks.append(_check("job_title", "Job title match", status, finding, fix))

    jd_degrees = _degrees_in(jd_text)
    if jd_degrees:
        resume_degrees = _degrees_in(resume.text)
        highest_required = max(jd_degrees, key=_DEGREE_ORDER.index) if jd_degrees & set(_DEGREE_ORDER) else None
        satisfied = bool(resume_degrees) and (
            highest_required is None
            or any(_DEGREE_ORDER.index(d) >= _DEGREE_ORDER.index(highest_required) for d in resume_degrees if d in _DEGREE_ORDER)
        )
        checks.append(_check(
            "education_match", "Education match",
            "pass" if satisfied else "fail",
            f"JD asks for: {', '.join(sorted(jd_degrees))}. Resume shows: {', '.join(sorted(resume_degrees)) or 'none detected'}.",
            "" if satisfied else "State your degree explicitly (e.g. 'Bachelor of Science in ...') so the ATS education parser finds it.",
        ))

    if resume.date_formats:
        styles = len(resume.date_formats)
        checks.append(_check(
            "dates", "Work history dates",
            "pass" if styles == 1 else "warn",
            f"Date formats found: {resume.date_formats}",
            "" if styles == 1 else "Use one consistent date format throughout, ideally 'Mon YYYY - Mon YYYY'.",
        ))
    else:
        checks.append(_check(
            "dates", "Work history dates", "fail",
            "No recognizable employment dates found.",
            "Add start and end dates (e.g. 'Jan 2022 - Present') to every position. ATS parsers need them to compute tenure.",
        ))

    wc = resume.word_count
    if 400 <= wc <= 1000:
        status, fix = "pass", ""
    elif wc < 400:
        status, fix = "warn", "The resume is short. Aim for 400-800 words with more accomplishment detail."
    else:
        status, fix = "warn", "The resume is long. Trim to under 1000 words; recruiters skim."
    checks.append(_check("word_count", "Word count", status, f"{wc} words.", fix))

    meta = resume.meta
    if meta.file_name:
        clean = bool(re.fullmatch(r"[\w\-. ]+", meta.file_name))
        ext_ok = meta.file_ext in {".docx", ".pdf", ".txt", ".json"}
        checks.append(_check(
            "file", "File type and name",
            "pass" if clean and ext_ok else "warn",
            f"{meta.file_name} ({meta.source_format})",
            "" if clean and ext_ok else "Use a simple file name (First_Last_Resume.pdf) and a .docx or text-based .pdf file.",
        ))

    return checks


# ─────────────────────────────────────────────────────────────────────────────
# Recruiter tips / quality
# ─────────────────────────────────────────────────────────────────────────────

def quality_checks(resume: ParsedResume, jd_text: str) -> list[dict]:
    checks = []
    text_lower = resume.text.lower()

    # Measurable results
    measurable_units = resume.bullets if len(resume.bullets) >= 3 else split_sentences(resume.text)
    quantified = [u for u in measurable_units if QUANTIFIED_RE.search(u)]
    count = len(quantified)
    checks.append(_check(
        "measurable_results", "Measurable results",
        "pass" if count >= 5 else ("warn" if count >= 2 else "fail"),
        f"{count} quantified statements found (Jobscan benchmark: 5+).",
        "" if count >= 5 else "Add numbers to more bullets: %, $, time saved, audience size, volume handled.",
    ))

    # Cliches and buzzwords
    found_cliches = sorted({c for c in CLICHES if count_occurrences(c, text_lower)})
    checks.append(_check(
        "words_to_avoid", "Words to avoid",
        "pass" if not found_cliches else ("warn" if len(found_cliches) <= 3 else "fail"),
        f"Found: {', '.join(found_cliches)}" if found_cliches else "No overused buzzwords or weak phrases detected.",
        "" if not found_cliches else "Replace cliches with concrete, quantified statements. Swap 'responsible for' with an action verb.",
    ))

    # Personal pronouns
    pronoun_hits = sum(len(re.findall(rf"\b{p}\b", text_lower)) for p in PERSONAL_PRONOUNS)
    checks.append(_check(
        "pronouns", "First-person pronouns",
        "pass" if pronoun_hits == 0 else "warn",
        f"{pronoun_hits} first-person pronouns found." if pronoun_hits else "No first-person pronouns.",
        "" if pronoun_hits == 0 else "Remove 'I', 'my', 'we'. Resume bullets start with action verbs.",
    ))

    # Keyword stuffing
    stuffed = top_repeated_tokens(resume.text)
    checks.append(_check(
        "repetition", "Keyword stuffing",
        "pass" if not stuffed else "warn",
        f"Heavily repeated terms: {', '.join(f'{t} ({c}x)' for t, c in stuffed)}" if stuffed else "No excessive term repetition.",
        "" if not stuffed else "Vary phrasing. Modern ATS and recruiters penalize obvious keyword stuffing.",
    ))

    # Bullet length
    long_bullets = [b for b in resume.bullets if len(b.split()) > 40]
    if resume.bullets:
        checks.append(_check(
            "bullet_length", "Bullet length",
            "pass" if not long_bullets else "warn",
            f"{len(long_bullets)} of {len(resume.bullets)} bullets exceed 40 words." if long_bullets
            else f"{len(resume.bullets)} bullets, all concise.",
            "" if not long_bullets else "Split long bullets. One accomplishment per bullet, under two lines.",
        ))

    # Readability
    flesch = flesch_reading_ease(resume.text)
    if flesch is not None:
        checks.append(_check(
            "readability", "Readability",
            "pass" if flesch >= 20 else "warn",
            f"Flesch Reading Ease: {flesch}.",
            "" if flesch >= 20 else "Sentences are dense. Shorten them and prefer common words.",
        ))

    # Years of experience vs JD
    req = required_years(jd_text)
    if req is not None:
        have = resume.experience_years
        if have >= req:
            status, fix = "pass", ""
        elif have >= req * 0.7:
            status, fix = "warn", "You are close to the stated requirement; make your dates prominent and complete."
        else:
            status, fix = "warn", "Stated experience appears below the JD requirement. Emphasize scope and adjacent experience."
        checks.append(_check(
            "experience_years", "Years of experience",
            status,
            f"JD asks for {req}+ years; resume date ranges total ~{have} years.",
            fix,
        ))

    # Seniority alignment
    jd_level = _seniority_of(jd_text[:400]) or _seniority_of(jd_text)
    resume_level = _seniority_of(resume.text)
    if jd_level and resume_level:
        checks.append(_check(
            "seniority", "Job level match",
            "pass" if jd_level == resume_level else "warn",
            f"JD level reads as '{jd_level}', resume reads as '{resume_level}'.",
            "" if jd_level == resume_level else "Mirror the role's level language in your title line and summary.",
        ))

    # Certifications mentioned by the JD
    jd_certs = {m.group(0).strip() for p in CERT_PATTERNS for m in re.finditer(p, jd_text.lower())}
    if jd_certs:
        missing = {c for c in jd_certs if not count_occurrences(c, text_lower)}
        checks.append(_check(
            "certifications", "Certifications",
            "pass" if not missing else "warn",
            f"JD mentions: {', '.join(sorted(jd_certs))}. Missing from resume: {', '.join(sorted(missing)) or 'none'}.",
            "" if not missing else "List matching certifications in a dedicated 'Certifications' section if you hold them.",
        ))

    return checks


# ─────────────────────────────────────────────────────────────────────────────
# Formatting
# ─────────────────────────────────────────────────────────────────────────────

def formatting_checks(resume: ParsedResume) -> list[dict]:
    checks = []
    meta = resume.meta

    if meta.source_format == "docx":
        checks.append(_check(
            "tables", "Tables",
            "pass" if meta.table_count == 0 else "fail",
            f"{meta.table_count} table(s) found." if meta.table_count else "No tables.",
            "" if meta.table_count == 0 else "Remove tables. Many ATS parsers read tables out of order or drop them.",
        ))
        checks.append(_check(
            "images", "Images and graphics",
            "pass" if meta.image_count == 0 else "fail",
            f"{meta.image_count} image(s) found." if meta.image_count else "No images.",
            "" if meta.image_count == 0 else "Remove images, icons, and photos. ATS parsers cannot read them.",
        ))
        if meta.header_footer_text:
            checks.append(_check(
                "header_footer", "Headers and footers", "warn",
                f"Content found in header/footer: '{meta.header_footer_text[:80]}'",
                "Move contact info out of the header/footer into the document body; some parsers skip them.",
            ))

    if meta.source_format == "pdf":
        checks.append(_check(
            "pdf_extraction", "PDF text extraction",
            "pass" if meta.extraction_ok else "fail",
            "Text extracts cleanly." if meta.extraction_ok else " ".join(meta.extraction_notes),
            "" if meta.extraction_ok else "Export a text-based PDF (no scans, no outlined fonts), or submit a .docx.",
        ))
        for note in meta.extraction_notes if meta.extraction_ok else []:
            checks.append(_check("pdf_encoding", "PDF font encoding", "warn", note,
                                 "Re-export the PDF with standard embedded fonts."))
        if meta.image_count:
            checks.append(_check(
                "images", "Images and graphics", "warn",
                f"{meta.image_count} embedded image(s) detected.",
                "Remove decorative images; ATS parsers ignore them and they can push text into odd positions.",
            ))

    exotic_bullets = sorted({m.group(1) for line in resume.lines if (m := EXOTIC_BULLET_RE.match(line.strip()))})
    checks.append(_check(
        "bullet_symbols", "Bullet symbols",
        "pass" if not exotic_bullets else "warn",
        f"Non-standard bullet characters: {' '.join(exotic_bullets)}" if exotic_bullets else "Standard bullet characters.",
        "" if not exotic_bullets else "Use plain round bullets (•) or hyphens. Decorative glyphs can corrupt parsing.",
    ))

    emojis = EMOJI_RE.findall(resume.text)
    checks.append(_check(
        "special_characters", "Emojis and special characters",
        "pass" if not emojis else "fail",
        f"{len(emojis)} emoji/special glyph(s) found: {' '.join(sorted(set(emojis))[:10])}" if emojis else "None found.",
        "" if not emojis else "Remove emojis and decorative glyphs entirely.",
    ))

    if resume.meta.source_format in {"pdf", "text"}:
        column_suspects = sum(1 for line in resume.lines if re.search(r"\S {6,}\S", line))
        if column_suspects >= 8:
            checks.append(_check(
                "columns", "Multi-column layout", "warn",
                f"{column_suspects} lines contain wide gaps, which suggests a multi-column layout.",
                "Prefer a single-column layout. Multi-column resumes are read out of order by older ATS parsers.",
            ))

    return checks
