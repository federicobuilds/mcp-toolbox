# ATS-MCP

A Model Context Protocol (MCP) server that scans resumes and cover letters against job descriptions the way a corporate ATS plus a Jobscan match report would: weighted match rate, keyword frequency tables, searchability checklist, recruiter tips, formatting audit, and per-keyword score gain estimates.

Pure Python engine, no external NLP dependencies.

## Tools

### Scanning

1. **`scan_resume(job_desc | jd_file, resume_text | resume_file, job_title="")`**
   Full match report:
   - `match_rate` (0-100, benchmark 75) with weighted per-category breakdown (hard skills 40, searchability 15, soft skills 10, other keywords 10, job title 8, formatting 5, quality 5, education 4, experience 3)
   - Hard/soft/other keyword tables with JD frequency vs resume frequency, match type (exact / synonym / abbreviation / stem), and required-flagging from JD requirement sentences
   - Searchability: email, phone, location, LinkedIn, standard section headings (EN + ES), job title match, education match, date formats, word count, file type
   - Recruiter tips: measurable results (5+ benchmark), words to avoid, first-person pronouns, keyword stuffing, bullet length, readability (Flesch), years of experience vs JD, seniority alignment, certifications
   - Formatting: tables, images, headers/footers (.docx), extraction health (.pdf), bullet glyphs, emojis, multi-column detection
   - Prioritized recommendations and `estimated_gains` (projected match rate per missing keyword added)
2. **`compare_keywords(...)`** - keyword frequency table only, smaller output
3. **`scan_cover_letter(job_desc | jd_file, letter_text | letter_file, company_name="")`** - hard-skill coverage, length, greeting, company mention, quantified achievements, cliches, readability
4. **`calculate_ats_score(...)`** - legacy alias for `scan_resume`

File inputs accept `.pdf`, `.docx`, `.txt`, `.md`, and `.json` (JSON Resume schema, flattened with standard headings and contact lines so checks evaluate content, not container).

### Utilities

5. **`scrape_job_posting(url)`** - extract JD text from a URL
6. **`read_resume_pdf(file_path)`** / **`read_document(file_path)`** - raw text extraction
7. **`save_cover_letter(content, output_path)`** - write a .docx
8. **`company_research(search_query)`** - DuckDuckGo search

### Prompts

`generate_search_query`, `resume_enhancer`, `gap_finder`, `generate_cover_letter`

## Architecture

```
main.py            MCP tool surface (thin)
ats/
  taxonomy.py      skill taxonomies, synonyms, abbreviations, stopwords,
                   cliches, section headings (EN/ES), degrees, certs, seniority
  textutils.py     stemmer, tokenizer, ngrams, readability, date parsing
  parsing.py       pdf/docx/json/text loading, formatting metadata,
                   section/contact/bullet/date extraction
  matching.py      JD keyword extraction, fuzzy frequency matching, title match
  checks.py        searchability / recruiter tips / formatting checklists
  scoring.py       weighted match rate, recommendations, gain estimates
  report.py        report assembly
```

## Usage

```bash
uv sync
uv run main.py            # stdio MCP server
```

Sample call once connected:

```
scan_resume(
  jd_file="/path/to/jd.txt",
  resume_file="/path/to/resume.json",
  job_title="Support & Deployment Specialist",
)
```
