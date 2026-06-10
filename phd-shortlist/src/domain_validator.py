"""
domain_validator.py — Wrong-domain and wrong-person contamination filters.

This is the most critical module for quality. It addresses:
  - Section 6.1: Same-name collisions
  - Section 6.2: Career-stage errors (grad students as PIs)
  - Section 6.3: Wrong-domain leakage from keyword overlap
  - Section 6.4: Eligibility filters in free-text

The key insight: a single filter is never enough. We apply a LAYERED approach:
  Layer 1: Citation/h-index floor (career stage)
  Layer 2: Concept/keyword domain check (wrong domain)
  Layer 3: Name + affiliation consistency check (same-name collision)
  Layer 4: Eligibility text scan (citizenship restrictions)
"""

import re
from typing import Optional
import anthropic

# ─── Layer 1: Career-stage thresholds ─────────────────────────────────────────

# Personal fellowship grant keywords that indicate the AWARDEE is a junior researcher
# (not a PI who can supervise PhDs)
JUNIOR_FELLOWSHIP_PATTERNS = [
    r"\bF31\b", r"\bF32\b",  # NIH Ruth Kirschstein pre/postdoc
    r"\bT32\b",               # NIH training grant (student-level)
    r"\bMSCA\s+(?:PF|postdoctoral\s+fellowship)\b",  # Marie Curie postdoc
    r"\bUKRI\s+studentship\b",
    r"\bDTP\b",               # UKRI Doctoral Training Partnership (student award)
    r"\bESRC\s+studentship\b",
    r"\bBBSRC\s+studentship\b",
    r"\bselfemployed\b",
    r"\bpostdoctoral\s+fellow(?:ship)?\b",  # if awardee title = postdoc
    r"\bPhD\s+student\b",
    r"\bdoctoral\s+candidate\b",
]

COMPILED_JUNIOR_PATTERNS = [re.compile(p, re.IGNORECASE) for p in JUNIOR_FELLOWSHIP_PATTERNS]

# Terms in position/title strings that confirm PI status
PI_TITLE_KEYWORDS = [
    "professor", "prof.", "associate professor", "assistant professor",
    "full professor", "chair", "director", "principal investigator",
    "group leader", "senior lecturer", "reader", "lecturer",  # UK titles
    "investigator", "faculty",
]


def is_junior_fellowship(text: str) -> bool:
    """Return True if grant/position text indicates a junior (non-PI) award."""
    for pattern in COMPILED_JUNIOR_PATTERNS:
        if pattern.search(text):
            return True
    return False


def has_pi_title(title_or_bio: str) -> bool:
    """Check if a title/bio string contains PI-level job titles."""
    lower = title_or_bio.lower()
    # First check for explicit non-PI indicators
    NON_PI_INDICATORS = [
        "phd student", "doctoral student", "graduate student",
        "postdoctoral fellow", "postdoc fellow", "research fellow",
        "supervised by", "advisor:", "under supervision",
    ]
    if any(indicator in lower for indicator in NON_PI_INDICATORS):
        return False
    return any(kw in lower for kw in PI_TITLE_KEYWORDS)


# ─── Layer 2: Domain leakage detection ────────────────────────────────────────

# Maps student research area keywords → required L0 concept categories from OpenAlex
# Any paper/grant that lacks ALL of these L0 domains should be flagged.
AREA_TO_EXPECTED_DOMAINS = {
    "medical image": {"Computer Science", "Medicine", "Engineering"},
    "ophthalmology": {"Medicine", "Biology"},
    "retinal": {"Medicine", "Biology"},
    "deep learning": {"Computer Science"},
    "machine learning": {"Computer Science"},
    "federated learning": {"Computer Science"},
    "natural language processing": {"Computer Science"},
    "computer vision": {"Computer Science"},
    "drug discovery": {"Chemistry", "Biology", "Medicine"},
    "genomics": {"Biology", "Medicine"},
    "neuroscience": {"Biology", "Medicine", "Psychology"},
    "ecology": {"Environmental Science", "Biology"},
    "climate": {"Environmental Science", "Geography"},
    "materials science": {"Engineering", "Chemistry", "Physics"},
    "robotics": {"Engineering", "Computer Science"},
    "quantum": {"Physics", "Chemistry"},
    "economics": {"Economics"},
    "political science": {"Political Science"},
    "history": {"History"},
    "sociology": {"Sociology"},
}

# Hard-reject concept combinations (domain is clearly wrong even if keywords overlap)
# Format: (student_domain_keyword, forbidden_l0_concept)
DOMAIN_EXCLUSION_RULES = [
    # If student is in biomedical/bio but paper is in History/Art → reject
    ("medical", "History"),
    ("medical", "Art"),
    ("medical", "Philosophy"),
    ("retinal", "History"),
    ("ophthalmology", "Geology"),
    ("biomaterial", "Political Science"),
    # If student is in CS/AI but paper is only History/Art → reject
    ("deep learning", "History"),
    ("machine learning", "Art"),
    # Ecology student shouldn't get military/defense or purely historical papers
    ("ecology", "Political Science"),
    ("ecology", "History"),   # fire archaeology mis-tagged as Environmental Science + History
    # Clinical psychology / therapy should not match literary/classical history papers
    ("clinical psychology", "History"),
    ("clinical psychology", "Art"),
    ("trauma therapy", "History"),
    ("trauma therapy", "Art"),
    ("ptsd", "History"),
    ("psychology", "History"),
    ("psychology", "Art"),
]


def check_domain_match(student_interests: list[str],
                        paper_l0_concepts: list[str],
                        paper_title: str,
                        paper_abstract: str = "") -> tuple[bool, str]:
    """
    Returns (is_match, reason).

    Logic:
      1. Map student interests to expected L0 domains.
      2. Check hard-exclusion rules.
      3. If paper has NO overlap with expected domains → flag as leakage.

    This catches the examples from Section 6.3:
      - "biodegradable plastic cartridges" (Engineering/Military) for a biomaterials student
        → title sounds like biomaterials but L0 domain ≠ Medicine/Biology
      - "trauma-informed" (History/Literature) for a psych student
        → L0 = History, not Psychology
    """
    combined_text = (paper_title + " " + (paper_abstract or "")).lower()
    paper_concepts_lower = [c.lower() for c in paper_l0_concepts]

    # Collect expected domains from student interests
    expected_domains: set[str] = set()
    relevant_area_keys: list[str] = []
    for interest in student_interests:
        interest_lower = interest.lower()
        for area_key, domains in AREA_TO_EXPECTED_DOMAINS.items():
            if area_key in interest_lower:
                expected_domains.update(domains)
                relevant_area_keys.append(area_key)

    # Hard exclusion check
    for area_key, forbidden_domain in DOMAIN_EXCLUSION_RULES:
        student_matches_area = any(area_key in i.lower() for i in student_interests)
        paper_has_forbidden = forbidden_domain.lower() in paper_concepts_lower
        if student_matches_area and paper_has_forbidden:
            return False, f"domain exclusion: student={area_key}, paper_l0={forbidden_domain}"

    # If we have expected domains, check for overlap
    if expected_domains:
        overlap = expected_domains.intersection(
            set(c.title() for c in paper_concepts_lower)
        )
        if not overlap:
            # No overlap: potential leakage — but we're lenient if keywords clearly match
            # (Some interdisciplinary work won't have perfect L0 alignment)
            keyword_signals = sum(1 for k in relevant_area_keys if k in combined_text)
            if keyword_signals == 0:
                return False, (
                    f"no domain overlap (expected={expected_domains}, "
                    f"got={paper_l0_concepts}) and no keyword signal"
                )

    return True, "domain check passed"


# ─── Layer 3: Same-name collision detection ───────────────────────────────────

def name_affiliation_consistent(
    candidate_name: str,
    candidate_affiliations: list[str],
    candidate_research_area: str,
    student_target_countries: list[str],
    expected_area_keywords: list[str],
) -> tuple[bool, str]:
    """
    Checks for same-name collisions by requiring:
      1. At least one affiliation is in a target country.
      2. The candidate's research area has meaningful overlap with student interests.

    For common names (e.g., 'Wei Wang', 'Sharma'), this significantly reduces
    the chance of surfacing the wrong person.
    """
    # Normalise country list
    from src.semantic_scholar import extract_affiliation_country
    aff_country = extract_affiliation_country(candidate_affiliations)

    # Country check
    if aff_country and aff_country not in student_target_countries:
        return False, f"affiliation country '{aff_country}' not in target list"

    # Research area overlap
    aff_text = " ".join(candidate_affiliations).lower()
    area_text = (candidate_research_area or "").lower()
    combined = aff_text + " " + area_text

    keyword_hits = sum(1 for kw in expected_area_keywords if kw.lower() in combined)
    if keyword_hits == 0 and len(expected_area_keywords) > 0:
        return False, (
            f"no keyword overlap between candidate area and student interests "
            f"(checked: {expected_area_keywords[:5]})"
        )

    return True, "name+affiliation check passed"


# ─── Layer 4: Eligibility text scanning ───────────────────────────────────────

# Patterns that restrict eligibility to domestic/EU students
INELIGIBLE_PATTERNS = [
    r"\bUK\s+(?:only|national|citizen|resident)\b",
    r"\bhome\s+fees?\s+only\b",
    r"\bhome\s+(?:student|applicant)s?\s+only\b",
    r"\bEU\s+(?:only|national|citizen|resident)\b",
    r"\bEEA\s+only\b",
    r"\bnon[- ]EU\s+(?:candidate|applicant|student)s?\s+(?:are\s+)?not\s+eligible\b",
    r"\bnot\s+(?:open|available)\s+to\s+(?:non[- ]EU|international|overseas)\b",
    r"\bno\s+(?:international|overseas)\s+(?:student|applicant)s?\b",
    r"\bnot\s+(?:open|available)\s+to\s+international\b",
    r"\bdomestic\s+(?:student|applicant)s?\s+only\b",
    r"\bcitizen(?:ship)?\s+(?:required|restriction)\b",
    r"\bwork\s+authoris?ation\s+required\b",
    r"\bmust\s+(?:be|have)\s+(?:a\s+)?(?:UK|US|Canadian|Australian)\s+cit(?:izen|izenship)\b",
    r"\bpermanent\s+residen(?:t|cy)\s+required\b",
]

COMPILED_INELIGIBLE = [re.compile(p, re.IGNORECASE) for p in INELIGIBLE_PATTERNS]


def check_eligibility(ad_text: str, student_nationality: str = "Indian") -> tuple[bool, str]:
    """
    Returns (is_eligible, reason).
    If any ineligibility pattern is found, returns False with the matched text.

    This is conservative: we err on the side of flagging ambiguous restrictions.
    Better to miss a borderline position than to send a student to apply for one
    they can't get.
    """
    for pattern in COMPILED_INELIGIBLE:
        match = pattern.search(ad_text)
        if match:
            return False, f"eligibility restriction detected: '{match.group()}'"

    return True, "no eligibility restrictions found"


# ─── LLM-based domain cross-check (for ambiguous cases) ───────────────────────

_anthropic_client = None

def _get_client():
    global _anthropic_client
    if _anthropic_client is None:
        _anthropic_client = anthropic.Anthropic()
    return _anthropic_client


def llm_domain_check(
    paper_title: str,
    paper_abstract: str,
    student_interests: list[str],
    model: str = "claude-haiku-4-5-20251001",
) -> tuple[bool, str]:
    """
    Use an LLM as a last-resort domain check for ambiguous cases where
    keyword matching is insufficient.

    This is called only when:
      1. The automated domain check is uncertain (not a hard reject)
      2. The paper title contains keywords that could belong to multiple domains

    We use Haiku (cheapest, fastest) since this is a binary classification task.

    Examples of ambiguous cases it resolves:
      - "biodegradable plastic cartridges" → military vs biomaterials
      - "high-elevation social-ecological systems" → fire archaeology vs ecology
      - "trauma-informed" → literary history vs clinical psychology
      - "DNA barcoding" → chromatin Hi-C vs plant taxonomy
    """
    client = _get_client()

    prompt = f"""You are a research domain classifier. Given a paper title and abstract, determine if this paper is relevant to a PhD student with the following research interests:

Student interests: {', '.join(student_interests)}

Paper title: {paper_title}
Paper abstract: {paper_abstract[:500] if paper_abstract else '(not available)'}

Answer with ONLY one of:
- RELEVANT: the paper is clearly in the student's research domain
- NOT_RELEVANT: the paper is clearly in a different domain
- UNCERTAIN: the relevance is genuinely unclear

Then on the next line, give a ONE-sentence reason.

Example output:
NOT_RELEVANT
This paper is about military ammunition design, not biomedical engineering."""

    try:
        msg = client.messages.create(
            model=model,
            max_tokens=100,
            messages=[{"role": "user", "content": prompt}],
        )
        text = msg.content[0].text.strip()
        lines = text.split("\n", 1)
        verdict = lines[0].strip().upper()
        reason = lines[1].strip() if len(lines) > 1 else "no reason given"

        if "NOT_RELEVANT" in verdict:
            return False, f"LLM: {reason}"
        elif "RELEVANT" in verdict:
            return True, f"LLM: {reason}"
        else:
            return True, f"LLM uncertain: {reason}"  # default to include if uncertain
    except Exception as e:
        # If LLM call fails, default to passing (don't block on tool failure)
        return True, f"LLM check skipped: {e}"
