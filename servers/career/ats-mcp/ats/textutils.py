"""Text primitives: stemming, tokenization, ngrams, readability, dates.

Pure functions, no I/O, no external dependencies.
"""

import re
from collections import Counter

from ats.taxonomy import STOPWORDS

# ─────────────────────────────────────────────────────────────────────────────
# Stemming
# ─────────────────────────────────────────────────────────────────────────────

def porter_stem(word: str) -> str:
    """Minimal Porter stemmer (steps 1a-1c, 2). Covers common suffixes."""
    if len(word) <= 3:
        return word
    w = word.lower()

    if w.endswith("sses"):
        w = w[:-2]
    elif w.endswith("ies"):
        w = w[:-2]
    elif w.endswith("ss"):
        pass
    elif w.endswith("s"):
        w = w[:-1]

    if w.endswith("eed"):
        if len(w) > 4:
            w = w[:-1]
    elif w.endswith("ing"):
        base = w[:-3]
        if len(base) >= 2:
            w = base
            if w.endswith(("at", "bl", "iz")):
                w += "e"
    elif w.endswith("ed"):
        base = w[:-2]
        if len(base) >= 2:
            w = base
            if w.endswith(("at", "bl", "iz")):
                w += "e"

    if w.endswith("y") and len(w) > 2 and w[-2] not in "aeiou":
        w = w[:-1] + "i"

    suffix_map = {
        "ational": "ate", "tional": "tion", "enci": "ence", "anci": "ance",
        "izer": "ize", "isation": "ize", "ization": "ize",
        "ation": "ate", "ator": "ate",
        "alism": "al", "iveness": "ive", "fulness": "ful", "ousness": "ous",
        "aliti": "al", "iviti": "ive", "biliti": "ble",
        "ment": "", "ness": "",
    }
    for suffix, replacement in suffix_map.items():
        if w.endswith(suffix) and len(w) - len(suffix) >= 2:
            w = w[:-len(suffix)] + replacement
            break

    return w


# ─────────────────────────────────────────────────────────────────────────────
# Tokenization / ngrams
# ─────────────────────────────────────────────────────────────────────────────

_TOKEN_RE = re.compile(r"\b[a-z][a-z0-9\+\#\.]*(?:/[a-z]+)*\b")
_WORD_RE = re.compile(r"\b[a-z][a-z0-9\+\#\.\-]*\b")

# Quantified achievement detector, shared by resume and cover letter checks
QUANTIFIED_RE = re.compile(
    r"\d+[\d,.]*\s*%|\$\s?\d"
    r"|\d+[\d,.]*\s*(?:x|k|m|mm|million|billion|hours?|days?|weeks?|users?|clients?|views?|followers?|subscribers?|leads?|downloads?)\b"
    r"|\b\d{2,}[\d,.]*\b",
    re.IGNORECASE,
)


def tokenize(text: str) -> list[str]:
    """Lowercase word tokens, stopwords and single chars removed."""
    tokens = _TOKEN_RE.findall(text.lower())
    return [t for t in tokens if t not in STOPWORDS and len(t) > 1]


def count_occurrences(term: str, text_lower: str) -> int:
    """Whole-word occurrence count of a term (word or phrase) in text."""
    pattern = r"(?<![a-z0-9])" + re.escape(term.lower()) + r"(?![a-z0-9])"
    return len(re.findall(pattern, text_lower))


def extract_ngrams(text: str, n: int) -> list[str]:
    """N-grams from lowered text, dropping grams made only of stopwords."""
    words = _WORD_RE.findall(text.lower())
    grams = []
    for i in range(len(words) - n + 1):
        gram = words[i:i + n]
        if all(w in STOPWORDS or len(w) <= 1 for w in gram):
            continue
        if gram[0] in STOPWORDS or gram[-1] in STOPWORDS:
            continue
        grams.append(" ".join(gram))
    return grams


def top_repeated_tokens(text: str, min_count: int = 8, max_ratio: float = 0.025) -> list[tuple[str, int]]:
    """Tokens repeated enough to look like keyword stuffing."""
    tokens = tokenize(text)
    if not tokens:
        return []
    counts = Counter(tokens)
    threshold = max(min_count, int(len(tokens) * max_ratio))
    return [(t, c) for t, c in counts.most_common(15) if c >= threshold]


# ─────────────────────────────────────────────────────────────────────────────
# Sentences / readability
# ─────────────────────────────────────────────────────────────────────────────

_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+|\n+")


def split_sentences(text: str) -> list[str]:
    parts = _SENTENCE_SPLIT_RE.split(text)
    return [p.strip() for p in parts if p and len(p.split()) >= 3]


def _syllables(word: str) -> int:
    word = word.lower().strip(".:;!?,")
    if not word:
        return 0
    vowels = "aeiouy"
    count = 0
    prev_vowel = False
    for ch in word:
        is_vowel = ch in vowels
        if is_vowel and not prev_vowel:
            count += 1
        prev_vowel = is_vowel
    if word.endswith("e") and count > 1:
        count -= 1
    return max(count, 1)


def flesch_reading_ease(text: str) -> float | None:
    """Flesch Reading Ease. None when there is too little prose to judge."""
    sentences = split_sentences(text)
    words = [w for s in sentences for w in s.split()]
    if len(sentences) < 3 or len(words) < 30:
        return None
    syllable_count = sum(_syllables(w) for w in words)
    score = 206.835 - 1.015 * (len(words) / len(sentences)) - 84.6 * (syllable_count / len(words))
    return round(score, 1)


# ─────────────────────────────────────────────────────────────────────────────
# Dates
# ─────────────────────────────────────────────────────────────────────────────

_MONTHS = (
    "jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec|"
    "january|february|march|april|june|july|august|september|october|november|december|"
    "ene|abr|ago|dic|enero|febrero|marzo|abril|mayo|junio|julio|agosto|septiembre|octubre|noviembre|diciembre"
)

DATE_PATTERNS = {
    "month_year": re.compile(rf"\b(?:{_MONTHS})\.?\s+\d{{4}}\b", re.IGNORECASE),
    "numeric_slash": re.compile(r"\b(?:0?[1-9]|1[0-2])/\d{4}\b"),
    "numeric_dash": re.compile(r"\b\d{4}-(?:0[1-9]|1[0-2])\b"),
    "year_only_range": re.compile(r"\b(19|20)\d{2}\s*[-\u2013\u2014]\s*(?:(19|20)\d{2}|present|current|actual|now)\b", re.IGNORECASE),
}

_RANGE_RE = re.compile(
    rf"((?:{_MONTHS})\.?\s+\d{{4}}|(?:0?[1-9]|1[0-2])/\d{{4}}|\d{{4}})\s*(?:[-\u2013\u2014]|to|a|hasta)\s*"
    rf"((?:{_MONTHS})\.?\s+\d{{4}}|(?:0?[1-9]|1[0-2])/\d{{4}}|\d{{4}}|present|current|actual|now|presente)",
    re.IGNORECASE,
)

_MONTH_INDEX = {}
for i, group in enumerate([
    ("jan", "january", "ene", "enero"), ("feb", "february", "febrero"),
    ("mar", "march", "marzo"), ("apr", "april", "abr", "abril"),
    ("may", "mayo"), ("jun", "june", "junio"), ("jul", "july", "julio"),
    ("aug", "august", "ago", "agosto"), ("sep", "sept", "september", "septiembre"),
    ("oct", "october", "octubre"), ("nov", "november", "noviembre"),
    ("dec", "december", "dic", "diciembre"),
]):
    for name in group:
        _MONTH_INDEX[name] = i + 1


def _to_year_month(fragment: str, default_month: int, now: tuple[int, int]) -> tuple[int, int] | None:
    frag = fragment.strip().lower().rstrip(".")
    if frag in {"present", "current", "actual", "now", "presente"}:
        return now
    m = re.match(r"(0?[1-9]|1[0-2])/(\d{4})$", frag)
    if m:
        return int(m.group(2)), int(m.group(1))
    m = re.match(r"([a-z]+)\.?\s+(\d{4})$", frag)
    if m and m.group(1) in _MONTH_INDEX:
        return int(m.group(2)), _MONTH_INDEX[m.group(1)]
    m = re.match(r"(\d{4})$", frag)
    if m:
        return int(m.group(1)), default_month
    return None


def find_date_ranges(text: str, now: tuple[int, int]) -> list[tuple[tuple[int, int], tuple[int, int]]]:
    """All (start, end) employment-style date ranges found in the text."""
    ranges = []
    for m in _RANGE_RE.finditer(text):
        start = _to_year_month(m.group(1), 1, now)
        end = _to_year_month(m.group(2), 12, now)
        if start and end and start <= end and 1950 <= start[0] <= now[0] + 1:
            ranges.append((start, end))
    return ranges


def total_experience_years(ranges: list[tuple[tuple[int, int], tuple[int, int]]]) -> float:
    """Union of date ranges in years (overlaps merged)."""
    if not ranges:
        return 0.0
    months = set()
    for (sy, sm), (ey, em) in ranges:
        start_idx = sy * 12 + (sm - 1)
        end_idx = ey * 12 + (em - 1)
        if end_idx - start_idx > 12 * 50:
            continue
        months.update(range(start_idx, end_idx + 1))
    return round(len(months) / 12, 1)


def detect_date_formats(text: str) -> dict[str, int]:
    """Count of each date format style present."""
    return {
        name: len(pattern.findall(text))
        for name, pattern in DATE_PATTERNS.items()
        if pattern.findall(text)
    }
