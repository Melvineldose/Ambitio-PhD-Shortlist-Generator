"""
semantic_scholar.py — Semantic Scholar API wrapper with PI-verification filters.

Key design decisions:
  - We query S2 by field-of-study keyword, not by raw name, to anchor results to the right domain.
  - We apply a citation/h-index floor to filter out grad students and fresh postdocs.
  - We verify institution affiliation to catch same-name collisions.
  - We never trust a paper's *last* author alone as the PI — we cross-check against lab pages when possible.
"""

import time
import requests
from typing import Optional

S2_BASE = "https://api.semanticscholar.org/graph/v1"
HEADERS = {"User-Agent": "Ambitio-PhD-Shortlist/1.0 (research tool)"}

# Minimum citation count to be considered a PI-level researcher
# (excludes most grad students and very junior postdocs)
MIN_CITATIONS_FOR_PI = 150
MIN_PAPERS_FOR_PI = 8

# Fields to request for authors
AUTHOR_FIELDS = (
    "authorId,name,affiliations,homepage,paperCount,citationCount,"
    "hIndex,papers.year,papers.title,papers.fieldsOfStudy,"
    "papers.citationCount,papers.externalIds,papers.venue"
)

PAPER_FIELDS = (
    "paperId,title,year,authors,fieldsOfStudy,citationCount,"
    "externalIds,venue,abstract"
)


def _get(url: str, params: dict = None, retries: int = 3) -> Optional[dict]:
    """Rate-limited GET with retry."""
    for attempt in range(retries):
        try:
            r = requests.get(url, params=params, headers=HEADERS, timeout=15)
            if r.status_code == 200:
                return r.json()
            if r.status_code == 429:
                wait = int(r.headers.get("Retry-After", 5))
                time.sleep(wait)
                continue
            if r.status_code == 404:
                return None
        except requests.RequestException:
            time.sleep(2 ** attempt)
    return None


def search_papers_by_query(query: str, limit: int = 50, year_from: int = 2019) -> list[dict]:
    """
    Search S2 for recent papers matching a query string.
    Returns raw paper dicts from S2.
    """
    params = {
        "query": query,
        "limit": limit,
        "fields": PAPER_FIELDS,
        "year": f"{year_from}-",
    }
    data = _get(f"{S2_BASE}/paper/search", params=params)
    if not data:
        return []
    return data.get("data", [])


def get_author_details(author_id: str) -> Optional[dict]:
    """Fetch full author profile from S2."""
    data = _get(
        f"{S2_BASE}/author/{author_id}",
        params={"fields": AUTHOR_FIELDS},
    )
    return data


def is_likely_pi(author: dict) -> tuple[bool, str]:
    """
    Heuristic filter: is this person likely a faculty PI?

    Returns (bool, reason_string).

    Criteria (all must pass):
      1. citationCount >= MIN_CITATIONS_FOR_PI
      2. paperCount >= MIN_PAPERS_FOR_PI
      3. hIndex >= 5
      4. Has an institutional affiliation (not just a name)

    These thresholds are deliberately conservative to avoid surfacing
    grad students as PIs. We accept some false negatives (junior faculty
    missed) in exchange for fewer false positives (grad students surfaced).
    """
    citations = author.get("citationCount", 0) or 0
    papers = author.get("paperCount", 0) or 0
    h_index = author.get("hIndex", 0) or 0
    affiliations = author.get("affiliations", []) or []

    if citations < MIN_CITATIONS_FOR_PI:
        return False, f"low citations ({citations} < {MIN_CITATIONS_FOR_PI})"
    if papers < MIN_PAPERS_FOR_PI:
        return False, f"low paper count ({papers} < {MIN_PAPERS_FOR_PI})"
    if h_index < 5:
        return False, f"low h-index ({h_index} < 5)"
    if not affiliations:
        return False, "no institutional affiliation found"

    return True, "passes PI heuristic"


def get_recent_papers_for_author(author_id: str, limit: int = 5) -> list[dict]:
    """Return up to `limit` most-cited recent papers for an author."""
    author = get_author_details(author_id)
    if not author:
        return []
    papers = author.get("papers", []) or []
    # Sort by citation count descending, filter to last 6 years
    recent = [p for p in papers if (p.get("year") or 0) >= 2019]
    recent.sort(key=lambda p: p.get("citationCount", 0) or 0, reverse=True)
    return recent[:limit]


def extract_affiliation_country(affiliations: list[dict | str]) -> Optional[str]:
    """
    Best-effort country extraction from S2 affiliation strings.
    S2 returns affiliations as strings like 'University of Toronto, Canada'
    or just 'MIT'.
    """
    COUNTRY_KEYWORDS = {
        "USA": ["united states", "usa", " us ", "america", "mit", "stanford",
                "harvard", "berkeley", "carnegie mellon", "cornell", "columbia",
                "yale", "princeton", "johns hopkins", "nyu", "usc", "ucla",
                "umich", "georgia tech", "uw", "caltech", "purdue", "ucsf",
                "mayo clinic", "nih "],
        "Canada": ["canada", "canadian", "toronto", "waterloo", "mcgill",
                   "ubc", "alberta", "montreal", "ottawa", "dalhousie"],
        "UK": ["united kingdom", " uk", "england", "scotland", "wales",
               "oxford", "cambridge", "imperial college", "ucl", "edinburgh",
               "manchester", "kcl", "king's college london", "bristol",
               "southampton", "sheffield", "nottingham"],
        "Australia": ["australia", "australian", "sydney", "melbourne",
                      "queensland", "unsw", "monash", "anu", "adelaide",
                      "western australia", "deakin", "flinders"],
        "Germany": ["germany", "german", "munich", "berlin", "heidelberg",
                    "max planck", "helmholtz", "tum ", "lmu "],
        "Netherlands": ["netherlands", "dutch", "amsterdam", "leiden",
                        "delft", "utrecht", "erasmus"],
        "Singapore": ["singapore", "nus ", "ntu ", "a*star"],
        "Switzerland": ["switzerland", "swiss", "zurich", "eth zurich",
                        "epfl", "lausanne", "bern", "basel"],
    }

    aff_text = " ".join(
        (a if isinstance(a, str) else a.get("name", "")) for a in affiliations
    ).lower()

    for country, keywords in COUNTRY_KEYWORDS.items():
        if any(kw in aff_text for kw in keywords):
            return country
    return None
