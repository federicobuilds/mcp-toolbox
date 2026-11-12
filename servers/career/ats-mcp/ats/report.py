"""Report assembly: full match report, cover letter scan, keyword table."""

import re

from ats.checks import formatting_checks, quality_checks, searchability_checks
from ats.matching import extract_jd_keywords, guess_job_title, match_keywords, title_match
from ats.parsing import ParsedResume, load_document, parse_resume_from_file, parse_resume_from_text
from ats.scoring import build_recommendations, compute_score, estimate_gains
from ats.taxonomy import CLICHES
from ats.textutils import QUANTIFIED_RE, count_occurrences, flesch_reading_ease


def _load_inputs(
    job_desc: str, resume_text: str, resume_file: str, jd_file: str
) -> tuple[str, ParsedResume]:
    if jd_file:
        job_desc, _ = load_document(jd_file)
    if resume_file:
        resume = parse_resume_from_file(resume_file)
    else:
        resume = parse_resume_from_text(resume_text)
    if not job_desc.strip() or not resume.text.strip():
        raise ValueError(
            "Both a job description and a resume are required. "
            "Provide job_desc/resume_text as text, or jd_file/resume_file as paths."
        )
    return job_desc, resume


def _rows_section(rows) -> dict:
    matched = [r.to_dict() for r in rows if r.matched]
    missing = [r.to_dict() for r in rows if not r.matched]
    return {
        "matched_count": len(matched),
        "total": len(rows),
        "matched": matched,
        "missing": missing,
    }


def build_match_report(
    job_desc: str = "",
    resume_text: str = "",
    resume_file: str = "",
    jd_file: str = "",
    job_title: str = "",
) -> dict:
    """Full Jobscan-style match report."""
    job_desc, resume = _load_inputs(job_desc, resume_text, resume_file, jd_file)
    if not job_title:
        job_title = guess_job_title(job_desc)

    rows = match_keywords(extract_jd_keywords(job_desc), resume.text)
    title_info = title_match(job_title, resume.text)
    searchability = searchability_checks(resume, job_desc, job_title)
    quality = quality_checks(resume, job_desc)
    formatting = formatting_checks(resume)
    score = compute_score(rows, searchability, quality, formatting, title_info)

    hard = [r for r in rows if r.category == "hard"]
    soft = [r for r in rows if r.category == "soft"]
    other = [r for r in rows if r.category == "other"]

    return {
        "match_rate": score["match_rate"],
        "target": score["target"],
        "verdict": (
            "above_target" if score["match_rate"] >= score["target"]
            else "close" if score["match_rate"] >= score["target"] - 10
            else "below_target"
        ),
        "job_title": title_info,
        "score_breakdown": score["breakdown"],
        "hard_skills": _rows_section(hard),
        "soft_skills": _rows_section(soft),
        "other_keywords": _rows_section(other),
        "searchability": searchability,
        "recruiter_tips": quality,
        "formatting": formatting,
        "recommendations": build_recommendations(score, rows, searchability, quality, formatting),
        "estimated_gains": estimate_gains(rows, score),
        "resume_stats": {
            "word_count": resume.word_count,
            "bullet_count": len(resume.bullets),
            "sections_found": sorted(resume.sections_found.keys()),
            "experience_years_detected": resume.experience_years,
            "source_format": resume.meta.source_format,
            **({"pages": resume.meta.pages} if resume.meta.pages else {}),
        },
    }


def build_keyword_table(
    job_desc: str = "",
    resume_text: str = "",
    resume_file: str = "",
    jd_file: str = "",
) -> dict:
    """Jobscan-style frequency comparison table only (no checklists)."""
    job_desc, resume = _load_inputs(job_desc, resume_text, resume_file, jd_file)
    rows = match_keywords(extract_jd_keywords(job_desc, max_other=20), resume.text)
    return {
        "keywords": [r.to_dict() for r in rows],
        "summary": {
            "hard_matched": sum(1 for r in rows if r.category == "hard" and r.matched),
            "hard_total": sum(1 for r in rows if r.category == "hard"),
            "soft_matched": sum(1 for r in rows if r.category == "soft" and r.matched),
            "soft_total": sum(1 for r in rows if r.category == "soft"),
            "other_matched": sum(1 for r in rows if r.category == "other" and r.matched),
            "other_total": sum(1 for r in rows if r.category == "other"),
        },
    }


def build_cover_letter_report(
    job_desc: str = "",
    letter_text: str = "",
    letter_file: str = "",
    jd_file: str = "",
    company_name: str = "",
) -> dict:
    """Cover letter scan: keyword alignment plus letter-specific checks."""
    if jd_file:
        job_desc, _ = load_document(jd_file)
    if letter_file:
        letter_text, _ = load_document(letter_file)
    if not job_desc.strip() or not letter_text.strip():
        raise ValueError("Both a job description and a cover letter are required.")

    rows = match_keywords(extract_jd_keywords(job_desc, max_other=10), letter_text)
    hard = [r for r in rows if r.category == "hard"]
    matched_hard = [r for r in hard if r.matched]

    word_count = len(re.findall(r"\b\w+\b", letter_text))
    letter_lower = letter_text.lower()
    checks = []

    if 200 <= word_count <= 450:
        checks.append({"id": "length", "status": "pass", "finding": f"{word_count} words."})
    else:
        checks.append({
            "id": "length", "status": "warn",
            "finding": f"{word_count} words.",
            "fix": "Aim for 250-400 words: three to four tight paragraphs.",
        })

    generic_greeting = bool(re.search(r"to whom it may concern|dear sir|dear madam|dear hiring", letter_lower))
    checks.append({
        "id": "greeting",
        "status": "warn" if generic_greeting else "pass",
        "finding": "Generic greeting detected." if generic_greeting else "No generic greeting detected.",
        **({"fix": "Address a named person or the team (e.g. 'Dear Marketing Team at Acme')."} if generic_greeting else {}),
    })

    if company_name:
        mentions = count_occurrences(company_name.lower(), letter_lower)
        checks.append({
            "id": "company_mention",
            "status": "pass" if mentions else "fail",
            "finding": f"Company mentioned {mentions} time(s).",
            **({} if mentions else {"fix": f"Name {company_name} explicitly and tie your interest to something specific about it."}),
        })

    quantified = len(QUANTIFIED_RE.findall(letter_text))
    checks.append({
        "id": "measurable_results",
        "status": "pass" if quantified >= 1 else "warn",
        "finding": f"{quantified} quantified statements.",
        **({} if quantified else {"fix": "Include at least one quantified achievement that mirrors the JD's priorities."}),
    })

    found_cliches = sorted({c for c in CLICHES if count_occurrences(c, letter_lower)})
    checks.append({
        "id": "words_to_avoid",
        "status": "pass" if not found_cliches else "warn",
        "finding": f"Found: {', '.join(found_cliches)}" if found_cliches else "No cliches detected.",
        **({} if not found_cliches else {"fix": "Replace cliches with specific evidence."}),
    })

    flesch = flesch_reading_ease(letter_text)
    if flesch is not None:
        checks.append({
            "id": "readability",
            "status": "pass" if flesch >= 40 else "warn",
            "finding": f"Flesch Reading Ease: {flesch}.",
            **({} if flesch >= 40 else {"fix": "Shorten sentences; a cover letter should read easily aloud."}),
        })

    coverage = round(len(matched_hard) / len(hard) * 100) if hard else 100
    return {
        "keyword_coverage_pct": coverage,
        "hard_skills_matched": [r.keyword for r in matched_hard],
        "hard_skills_missing": [r.keyword for r in hard if not r.matched][:10],
        "checks": checks,
        "recommendation": (
            "Good alignment. Mirror one or two more JD phrases if natural."
            if coverage >= 50 else
            "Weak alignment. Weave the JD's top hard skills into your evidence paragraphs."
        ),
    }
