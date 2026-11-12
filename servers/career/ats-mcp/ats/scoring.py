"""Match-rate scoring: weighted category model, recommendations, gain estimates."""

from ats.matching import FUZZY_WEIGHT, KeywordRow

TARGET_RATE = 75.0

# Category weights sum to 100
WEIGHTS = {
    "hard_skills": 40.0,
    "soft_skills": 10.0,
    "other_keywords": 10.0,
    "job_title": 8.0,
    "education": 4.0,
    "experience": 3.0,
    "searchability": 15.0,
    "quality": 5.0,
    "formatting": 5.0,
}

_STATUS_VALUE = {"pass": 1.0, "warn": 0.5, "fail": 0.0}


def _keyword_category_score(rows: list[KeywordRow]) -> tuple[float, float]:
    """(earned, possible) frequency-weighted keyword credit.

    Each keyword contributes its JD frequency (capped at 3 so one repeated
    term cannot dominate), doubled when the JD states it as a requirement.
    Fuzzy matches earn partial credit.
    """
    earned = 0.0
    possible = 0.0
    for row in rows:
        weight = min(row.jd_count, 3) * (2.0 if row.required else 1.0)
        possible += weight
        if row.matched:
            earned += weight * FUZZY_WEIGHT.get(row.match_type or "exact", 1.0)
    return earned, possible


def _fraction(rows: list[KeywordRow]) -> float:
    earned, possible = _keyword_category_score(rows)
    return earned / possible if possible else 1.0


def _checklist_fraction(checks: list[dict]) -> float:
    if not checks:
        return 1.0
    return sum(_STATUS_VALUE[c["status"]] for c in checks) / len(checks)


def _pull_check(checks: list[dict], check_id: str) -> dict | None:
    return next((c for c in checks if c["id"] == check_id), None)


def compute_score(
    keyword_rows: list[KeywordRow],
    searchability: list[dict],
    quality: list[dict],
    formatting: list[dict],
    title_info: dict,
) -> dict:
    hard = [r for r in keyword_rows if r.category == "hard"]
    soft = [r for r in keyword_rows if r.category == "soft"]
    other = [r for r in keyword_rows if r.category == "other"]

    fractions: dict[str, float] = {
        "hard_skills": _fraction(hard),
        "soft_skills": _fraction(soft),
        "other_keywords": _fraction(other),
        "quality": _checklist_fraction(quality),
        "formatting": _checklist_fraction(formatting),
    }

    # Job title
    if title_info.get("provided"):
        fractions["job_title"] = 1.0 if title_info["exact"] else (title_info["coverage"] * 0.6)
    else:
        fractions["job_title"] = 1.0  # not assessable, do not penalize

    # Education and experience come from dedicated searchability/quality checks
    edu = _pull_check(searchability, "education_match")
    fractions["education"] = _STATUS_VALUE[edu["status"]] if edu else 1.0
    exp = _pull_check(quality, "experience_years")
    fractions["experience"] = _STATUS_VALUE[exp["status"]] if exp else 1.0

    # Remaining searchability items (exclude ones scored separately)
    fractions["searchability"] = _checklist_fraction(
        [c for c in searchability if c["id"] not in {"education_match", "job_title"}]
    )

    breakdown = {}
    total = 0.0
    for category, weight in WEIGHTS.items():
        points = fractions[category] * weight
        total += points
        breakdown[category] = {
            "score": round(points, 1),
            "max": weight,
            "fill": round(fractions[category] * 100),
        }

    return {"match_rate": round(total, 1), "target": TARGET_RATE, "breakdown": breakdown}


def estimate_gains(keyword_rows: list[KeywordRow], score: dict) -> list[dict]:
    """Estimated match-rate gain for adding each missing keyword, best first."""
    gains = []
    for category, weight_key in (("hard", "hard_skills"), ("soft", "soft_skills"), ("other", "other_keywords")):
        rows = [r for r in keyword_rows if r.category == category]
        _, possible = _keyword_category_score(rows)
        if not possible:
            continue
        weight = WEIGHTS[weight_key]
        for row in rows:
            if row.matched:
                continue
            kw_weight = min(row.jd_count, 3) * (2.0 if row.required else 1.0)
            gains.append({
                "keyword": row.keyword,
                "category": category,
                "required": row.required,
                "jd_count": row.jd_count,
                "estimated_gain": round(kw_weight / possible * weight, 1),
            })
    gains.sort(key=lambda g: -g["estimated_gain"])

    running = score["match_rate"]
    for gain in gains:
        running = min(100.0, running + gain["estimated_gain"])
        gain["projected_rate"] = round(running, 1)
    return gains[:12]


def build_recommendations(
    score: dict,
    keyword_rows: list[KeywordRow],
    searchability: list[dict],
    quality: list[dict],
    formatting: list[dict],
) -> list[str]:
    recs = []
    rate = score["match_rate"]

    if rate >= TARGET_RATE:
        recs.append(f"Match rate {rate}% meets the {TARGET_RATE:.0f}% interview benchmark. Polish, don't rewrite.")
    elif rate >= 55:
        recs.append(f"Match rate {rate}% is below the {TARGET_RATE:.0f}% benchmark. Add the top missing keywords below to close the gap.")
    else:
        recs.append(f"Match rate {rate}% is well below the {TARGET_RATE:.0f}% benchmark. This resume needs targeted tailoring for this JD.")

    missing_required = [r.keyword for r in keyword_rows if r.required and not r.matched]
    if missing_required:
        recs.append(f"The JD states these as requirements and the resume lacks them: {', '.join(missing_required[:8])}.")

    missing_hard = [r.keyword for r in keyword_rows if r.category == "hard" and not r.matched and not r.required]
    if missing_hard:
        recs.append(f"Missing hard skills (add only the ones you genuinely have): {', '.join(missing_hard[:8])}.")

    fuzzy = [r for r in keyword_rows if r.matched and r.match_type != "exact"]
    if len(fuzzy) >= 3:
        examples = "; ".join(f"'{r.keyword}' matched via {', '.join(r.matched_via[:2]) or r.match_type}" for r in fuzzy[:3])
        recs.append(f"{len(fuzzy)} keywords matched only approximately ({examples}). Use the JD's exact wording where truthful.")

    underrepresented = [
        r for r in keyword_rows
        if r.matched and r.category == "hard" and r.jd_count >= 3 and r.resume_count == 1
    ]
    if underrepresented:
        recs.append(
            "These skills are central to the JD but appear only once in the resume: "
            + ", ".join(r.keyword for r in underrepresented[:5])
            + ". Reinforce them in a second bullet or the summary."
        )

    for check in searchability + quality + formatting:
        if check["status"] == "fail" and check.get("fix"):
            recs.append(check["fix"])

    return recs[:12]
