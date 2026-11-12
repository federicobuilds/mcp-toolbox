"""ATS-MCP: Jobscan-grade resume and cover letter scanning over MCP."""

import ipaddress
import socket
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup
from docx import Document
from duckduckgo_search import DDGS
from mcp.server.fastmcp import FastMCP

from ats import build_cover_letter_report, build_keyword_table, build_match_report
from ats.parsing import load_document

MAX_TOOL_TEXT = 20_000
MAX_FETCH_BYTES = 2_000_000

mcp = FastMCP("JobApply")


# ─────────────────────────────────────────────────────────────────────────────
# Core scanning tools
# ─────────────────────────────────────────────────────────────────────────────

@mcp.tool()
def scan_resume(
    job_desc: str = "",
    resume_text: str = "",
    resume_file: str = "",
    jd_file: str = "",
    job_title: str = "",
) -> dict:
    """
    Full ATS match report for a resume against a job description, modeled on a
    Jobscan match report. Returns:
    - match_rate (0-100, benchmark 75) with a weighted per-category breakdown
    - hard/soft/other keyword tables with JD frequency vs resume frequency,
      match type (exact/synonym/abbreviation/stem), and required-flagging
    - searchability checklist (contact info, LinkedIn, standard section
      headings, job title match, education match, dates, word count, file)
    - recruiter tips (measurable results, words to avoid, pronouns, keyword
      stuffing, bullet length, readability, years of experience, seniority,
      certifications)
    - formatting checks (tables, images, headers/footers, bullet glyphs,
      emojis, multi-column layout, PDF extraction health)
    - prioritized recommendations and per-keyword estimated score gains

    Accepts text directly (job_desc/resume_text) or file paths
    (jd_file/resume_file). Files may be .pdf, .docx, .txt, .md, or .json
    (JSON Resume schema). File paths take precedence over inline text.
    job_title improves the title-match check; when omitted it is guessed from
    the JD's first line.
    """
    try:
        return build_match_report(job_desc, resume_text, resume_file, jd_file, job_title)
    except Exception as e:
        return {"error": str(e)}


@mcp.tool()
def compare_keywords(
    job_desc: str = "",
    resume_text: str = "",
    resume_file: str = "",
    jd_file: str = "",
) -> dict:
    """
    Jobscan-style keyword frequency table only: every scoreable JD keyword with
    its JD count, resume count, matched flag, and match type. Faster and
    smaller than scan_resume when you only need the keyword gap.
    """
    try:
        return build_keyword_table(job_desc, resume_text, resume_file, jd_file)
    except Exception as e:
        return {"error": str(e)}


@mcp.tool()
def scan_cover_letter(
    job_desc: str = "",
    letter_text: str = "",
    letter_file: str = "",
    jd_file: str = "",
    company_name: str = "",
) -> dict:
    """
    Cover letter scan against a job description: hard-skill coverage,
    length, greeting quality, company mention, quantified achievements,
    cliches, and readability. Pass company_name to verify the letter
    actually names the employer.
    """
    try:
        return build_cover_letter_report(job_desc, letter_text, letter_file, jd_file, company_name)
    except Exception as e:
        return {"error": str(e)}


@mcp.tool()
def calculate_ats_score(
    job_desc: str = "",
    resume_text: str = "",
    resume_file: str = "",
    jd_file: str = "",
) -> dict:
    """
    Legacy tool. Returns the full scan_resume match report, extended with the
    pre-1.0 keys for older callers: ats_score (== match_rate),
    matched_keywords (flat list), and missing_keywords (keyword/category/
    jd_freq/priority dicts). Prefer scan_resume for new integrations.
    """
    report = scan_resume(job_desc, resume_text, resume_file, jd_file)
    if "error" in report:
        return report
    sections = ("hard_skills", "soft_skills", "other_keywords")
    report["ats_score"] = report["match_rate"]
    report["matched_keywords"] = [k["keyword"] for s in sections for k in report[s]["matched"]]
    report["missing_keywords"] = [
        {
            "keyword": k["keyword"],
            "category": k["category"],
            "jd_freq": k["jd_count"],
            "priority": "high" if k["category"] == "hard" or k["required"]
            else ("medium" if k["category"] == "soft" else "low"),
        }
        for s in sections for k in report[s]["missing"]
    ]
    return report


# ─────────────────────────────────────────────────────────────────────────────
# Document / web utilities
# ─────────────────────────────────────────────────────────────────────────────

def _validate_url(url: str) -> str | None:
    """Reject non-http(s) schemes and hosts that resolve to private/local addresses."""
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"}:
        return "Only http/https URLs are supported."
    host = parsed.hostname
    if not host:
        return "URL has no host."
    try:
        infos = socket.getaddrinfo(host, None)
    except socket.gaierror:
        return f"Could not resolve host: {host}"
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
            return "URL resolves to a private or local address."
    return None


@mcp.tool()
def scrape_job_posting(url: str) -> str:
    """
    Extracts job description text from the given job posting URL by stripping
    scripts/styles and returning the page's textual content. Only public
    http/https hosts are fetched; downloads are capped at 2 MB.
    """
    try:
        for _ in range(5):
            error = _validate_url(url)
            if error:
                return f"Error: {error}"
            response = requests.get(
                url, timeout=30, headers={"User-Agent": "Mozilla/5.0"},
                allow_redirects=False, stream=True,
            )
            if response.is_redirect or response.is_permanent_redirect:
                location = response.headers.get("Location", "")
                response.close()
                if not location:
                    return "Error: redirect with no Location header."
                url = urljoin(url, location)
                continue
            response.raise_for_status()
            raw = response.raw.read(MAX_FETCH_BYTES, decode_content=True)
            encoding = response.encoding or "utf-8"
            response.close()
            soup = BeautifulSoup(raw.decode(encoding, errors="replace"), "html.parser")
            for tag in soup(["script", "style", "nav", "footer"]):
                tag.decompose()
            return soup.get_text(separator=" ", strip=True)[:MAX_TOOL_TEXT]
        return "Error: too many redirects."
    except requests.exceptions.RequestException as e:
        return f"Error fetching URL: {e}"


@mcp.tool()
def read_resume_pdf(file_path: str) -> str:
    """
    Reads and extracts plain text from a PDF resume. Uses the same extraction
    pipeline as scan_resume; output is capped at 20k characters.
    """
    try:
        text, _ = load_document(file_path)
        return text[:MAX_TOOL_TEXT]
    except Exception as e:
        return f"Error reading PDF: {e}"


@mcp.tool()
def read_document(file_path: str) -> str:
    """
    Reads .txt, .md, .docx, .pdf, or .json (JSON Resume) documents and returns
    plain text via the same extraction pipeline as scan_resume.
    """
    try:
        text, _ = load_document(file_path)
        return text[:MAX_TOOL_TEXT]
    except Exception as e:
        return f"Error reading document: {e}"


@mcp.tool()
def save_cover_letter(content: str, output_path: str) -> str:
    """Write the supplied letter as a Word document."""
    try:
        letter = Document()
        for block in content.strip().split("\n\n"):
            letter.add_paragraph(block)
        letter.save(output_path)
    except (OSError, ValueError) as error:
        return f"Error saving cover letter: {error}"
    return f"Saved Word document at {output_path}"


@mcp.tool()
def company_research(search_query: str, max_results: int = 10) -> list:
    """Return titles, URLs and snippets from public company search results."""
    with DDGS() as search:
        matches = search.text(search_query, max_results=max_results)
        return [{key: match.get(key) for key in ("title", "href", "body")} for match in matches]


@mcp.prompt()
def generate_search_query(job_desc: str) -> str:
    """Suggest focused searches for a cover letter."""
    return (
        "Propose three to five search phrases. Use the employer and team named in the posting. "
        "Look for published work, recent announcements, and information from the employer itself. "
        "Return only the search phrases.\n\nPosting:\n" + job_desc
    )


@mcp.prompt()
def resume_enhancer(job_desc: str, resume_content: str) -> str:
    """Find edits supported by the candidate's actual experience."""
    return (
        "Identify resume edits supported by the candidate's existing record. "
        "Prefer concrete outcomes and terms relevant to the role. "
        "Use scan_resume to compare the original and revised versions.\n\n"
        f"Posting:\n{job_desc}\n\nCandidate record:\n{resume_content}"
    )


@mcp.prompt()
def gap_finder(job_desc: str, resume_content: str) -> str:
    """Describe requirements that the supplied resume does not demonstrate."""
    return (
        "List requirements that have weak or missing evidence in the candidate record. "
        "For each requirement, suggest how the candidate could document existing evidence "
        "or build the skill. Keep recommendations separate from established experience.\n\n"
        f"Posting:\n{job_desc}\n\nCandidate record:\n{resume_content}"
    )


@mcp.prompt()
def generate_cover_letter(job_desc: str, resume_context: str = "", profile_context: str = "", company_context: str = "") -> str:
    """Draft a letter from the provided role and candidate evidence."""
    return (
        "Draft a brief letter connecting relevant candidate achievements to the role. "
        "Use the supplied employer context where it supports a specific point. "
        "Leave out unsupported claims and run scan_cover_letter on the draft.\n\n"
        f"Posting:\n{job_desc}\n\nResume evidence:\n{resume_context}\n\n"
        f"Candidate priorities:\n{profile_context}\n\nEmployer evidence:\n{company_context}"
    )


if __name__ == "__main__":
    mcp.run()
