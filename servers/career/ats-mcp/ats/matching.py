"""Job-description keyword extraction and resume matching.

Produces Jobscan-style frequency rows: each keyword with its JD count,
resume count, and how it matched (exact, synonym, abbreviation, stem).
"""

import re
from collections import Counter
from dataclasses import dataclass, field

from ats.taxonomy import (
    ABBREVIATION_MAP,
    HARD_SKILLS,
    REQUIREMENT_CUES,
    SOFT_SKILLS,
    STOPWORDS,
    SYNONYM_LOOKUP,
)
from ats.textutils import count_occurrences, extract_ngrams, porter_stem, split_sentences, tokenize

FUZZY_WEIGHT = {"exact": 1.0, "stem": 0.8, "synonym": 0.8, "abbreviation": 0.6}


@dataclass
class KeywordRow:
    keyword: str
    category: str                     # hard | soft | other
    jd_count: int
    resume_count: int = 0
    matched: bool = False
    match_type: str | None = None     # exact | stem | synonym | abbreviation
    required: bool = False
    matched_via: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        d = {
            "keyword": self.keyword,
            "category": self.category,
            "jd_count": self.jd_count,
            "resume_count": self.resume_count,
            "matched": self.matched,
            "match_type": self.match_type,
            "required": self.required,
        }
        if self.matched_via:
            d["matched_via"] = self.matched_via
        return d


def _requirement_sentences(jd_text: str) -> list[str]:
    return [
        s.lower() for s in split_sentences(jd_text)
        if any(cue in s.lower() for cue in REQUIREMENT_CUES)
    ]


def _abbrev_forms(term: str) -> set[str]:
    """Every abbreviation-relationship surface form of a term, both directions."""
    forms = set()
    if term in ABBREVIATION_MAP:
        forms.add(ABBREVIATION_MAP[term])
    forms.update(abbr for abbr, full in ABBREVIATION_MAP.items() if full == term)
    return forms


def _variants(term: str) -> set[str]:
    """All alternate surface forms of a term: abbreviations plus synonyms."""
    term_l = term.lower()
    forms = _abbrev_forms(term_l)
    if term_l in SYNONYM_LOOKUP:
        forms |= SYNONYM_LOOKUP[term_l]
    forms.discard(term_l)
    return forms


def extract_jd_keywords(jd_text: str, max_other: int = 15) -> list[KeywordRow]:
    """Pull scoreable keywords out of a job description.

    Hard and soft skills come from the taxonomy. "Other" keywords are
    repeated domain ngrams and high-frequency single tokens the taxonomy
    does not know about.
    """
    jd_lower = jd_text.lower()
    req_sentences = _requirement_sentences(jd_text)
    rows: list[KeywordRow] = []
    claimed_terms: set[str] = set()

    def is_required(term: str) -> bool:
        forms = {term} | _variants(term)
        return any(form in s for form in forms for s in req_sentences)

    # Taxonomy skills, deduplicated by synonym group (keep most frequent form)
    for category, skill_set in (("hard", HARD_SKILLS), ("soft", SOFT_SKILLS)):
        seen_groups: dict[frozenset, KeywordRow] = {}
        for skill in skill_set:
            count = count_occurrences(skill, jd_lower)
            if count == 0:
                continue
            group = frozenset(SYNONYM_LOOKUP.get(skill, {skill}))
            existing = seen_groups.get(group)
            if existing:
                existing.required = existing.required or is_required(skill)
                if count > existing.jd_count:
                    claimed_terms.add(existing.keyword)
                    existing.keyword = skill
                    existing.jd_count = count
                claimed_terms.add(skill)
                continue
            row = KeywordRow(keyword=skill, category=category, jd_count=count, required=is_required(skill))
            seen_groups[group] = row
            rows.append(row)
            claimed_terms.add(skill)

    # Repeated domain ngrams not already claimed by the taxonomy
    ngram_counts = Counter(extract_ngrams(jd_text, 2)) + Counter(extract_ngrams(jd_text, 3))
    other_candidates: list[tuple[str, int]] = []
    for gram, count in ngram_counts.items():
        if count < 2 or gram in claimed_terms:
            continue
        if any(claimed in gram or gram in claimed for claimed in claimed_terms):
            continue
        other_candidates.append((gram, count))

    # High-frequency single tokens the taxonomy missed
    token_counts = Counter(tokenize(jd_text))
    for token, count in token_counts.items():
        if count < 3 or token in claimed_terms or len(token) < 3:
            continue
        if any(token in claimed for claimed in claimed_terms):
            continue
        other_candidates.append((token, count))

    other_candidates.sort(key=lambda x: -x[1])
    for gram, count in other_candidates[:max_other]:
        rows.append(KeywordRow(keyword=gram, category="other", jd_count=count, required=is_required(gram)))

    rows.sort(key=lambda r: ({"hard": 0, "soft": 1, "other": 2}[r.category], -r.jd_count))
    return rows


def match_keywords(rows: list[KeywordRow], resume_text: str) -> list[KeywordRow]:
    """Fill each KeywordRow with resume counts and match type."""
    resume_lower = resume_text.lower()
    resume_tokens = Counter(tokenize(resume_text))
    stem_map: dict[str, set[str]] = {}
    for token in resume_tokens:
        stem_map.setdefault(porter_stem(token), set()).add(token)

    for row in rows:
        kw = row.keyword.lower()

        exact = count_occurrences(kw, resume_lower)
        if exact:
            row.resume_count, row.matched, row.match_type = exact, True, "exact"
            continue

        # Alternate surface forms: synonyms and abbreviations.
        # Deterministic classification: any non-abbreviation hit counts as a
        # synonym match; only pure-abbreviation hits classify as abbreviation.
        abbrev_forms = _abbrev_forms(kw)
        matched_via = []
        variant_count = 0
        synonym_hit = False
        for variant in sorted(_variants(kw)):
            vcount = count_occurrences(variant, resume_lower)
            if vcount:
                matched_via.append(variant)
                variant_count += vcount
                if variant not in abbrev_forms:
                    synonym_hit = True
        if variant_count:
            row.resume_count = variant_count
            row.matched = True
            row.match_type = "synonym" if synonym_hit else "abbreviation"
            row.matched_via = matched_via
            continue

        # Stem match, single-word keywords only
        if " " not in kw and "/" not in kw:
            stem = porter_stem(kw)
            stem_hits = stem_map.get(stem, set()) - {kw}
            if stem_hits:
                row.resume_count = sum(resume_tokens[t] for t in stem_hits)
                row.matched = True
                row.match_type = "stem"
                row.matched_via = sorted(stem_hits)

    return rows


def title_match(job_title: str, resume_text: str) -> dict:
    """Jobscan-style job title check: exact title present, or partial overlap."""
    title = job_title.strip().lower()
    if not title:
        return {"provided": False, "exact": False, "partial": False, "coverage": 0.0}
    resume_lower = resume_text.lower()
    exact = count_occurrences(title, resume_lower) > 0
    content_words = [w for w in re.findall(r"[a-z0-9+#]+", title) if w not in STOPWORDS and len(w) > 1]
    if content_words:
        hits = sum(1 for w in content_words if count_occurrences(w, resume_lower) > 0)
        coverage = round(hits / len(content_words), 2)
    else:
        coverage = 0.0
    return {
        "provided": True,
        "title": job_title.strip(),
        "exact": exact,
        "partial": coverage >= 0.5,
        "coverage": coverage,
    }


def guess_job_title(jd_text: str) -> str:
    """First plausible title-like fragment of the JD."""
    for line in jd_text.splitlines():
        stripped = line.strip().strip("#*").strip()
        if not stripped:
            continue
        if len(stripped) <= 80 and 1 <= len(stripped.split()) <= 10 and not stripped.endswith(":"):
            return stripped.rstrip(".")
        # Long intro line: take the leading segment before punctuation
        fragment = re.split(r"[,.|\u2013\u2014(]| - ", stripped)[0].strip()
        if 1 <= len(fragment.split()) <= 8 and len(fragment) <= 60:
            return fragment
        break
    return ""
