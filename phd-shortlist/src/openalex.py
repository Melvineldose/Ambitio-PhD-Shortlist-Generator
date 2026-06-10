"""
openalex.py — OpenAlex API wrapper.

OpenAlex is used as a CROSS-VALIDATION source alongside Semantic Scholar:
  - Provides institutional affiliation from ORCID/ROR (more structured than S2)
  - Grants data via Funder field
  - "Works" endpoint gives paper DOIs for verifiable evidence links
  - Concept tags help with domain-validation of grants/papers

We use OpenAlex's concept hierarchy to catch wrong-domain leakage:
  a grant in "L0:Computer Science > L1:Artificial Intelligence > L2:Computer Vision"
  is very different from one in "L0:Medicine > L1:Ophthalmology".
"""

import time
import requests
from typing import Optional

OA_BASE = "https://api.openalex.org"
HEADERS = {
    "User-Agent": "Ambitio-PhD-Shortlist/1.0 (mailto:tech@ambitio.club)",
}

# OpenAlex concept IDs for major discipline groups (L0 = top level)
# Used for domain-leakage detection
DOMAIN_CONCEPTS = {
    # Top-level OpenAlex concept IDs
    "computer_science": "C41008148",
    "medicine": "C71924100",
    "biology": "C86803240",
    "chemistry": "C185592680",
    "physics": "C121332964",
    "engineering": "C119857082",
    "psychology": "C15744967",
    "history": "C95457728",
    "art": "C142362112",
    "philosophy": "C138885662",
    "mathematics": "C33923547",
    "economics": "C162324750",
    "political_science": "C17744445",
    "sociology": "C144024400",
    "geography": "C205901397",
    "environmental_science": "C39432304",
}


def _get(url: str, params: dict = None, retries: int = 3) -> Optional[dict]:
    for attempt in range(retries):
        try:
            r = requests.get(url, params=params, headers=HEADERS, timeout=15)
            if r.status_code == 200:
                return r.json()
            if r.status_code == 429:
                time.sleep(5)
                continue
        except requests.RequestException:
            time.sleep(2 ** attempt)
    return None


def search_authors(query: str, filters: str = "", per_page: int = 25) -> list[dict]:
    """
    Search OpenAlex authors by name + optional filter string.
    Example filter: 'last_known_institution.country_code:US'
    """
    params = {
        "search": query,
        "per-page": per_page,
        "select": "id,display_name,last_known_institution,works_count,cited_by_count,x_concepts,summary_stats",
    }
    if filters:
        params["filter"] = filters
    data = _get(f"{OA_BASE}/authors", params=params)
    if not data:
        return []
    return data.get("results", [])


def get_author_works(author_id: str, limit: int = 10, year_from: int = 2020) -> list[dict]:
    """
    Fetch recent works for an OA author ID (format: A1234567890).
    Returns works sorted by cited_by_count descending.
    """
    oa_id = author_id if author_id.startswith("A") else f"A{author_id}"
    params = {
        "filter": f"author.id:{oa_id},publication_year:>{year_from - 1}",
        "sort": "cited_by_count:desc",
        "per-page": limit,
        "select": "id,title,doi,publication_year,cited_by_count,concepts,host_venue,authorships",
    }
    data = _get(f"{OA_BASE}/works", params=params)
    if not data:
        return []
    return data.get("results", [])


def get_concept_ancestry(work: dict) -> list[str]:
    """
    Return the L0-level concept names for a paper/grant.
    Used for domain-leakage checks: if a paper's L0 concepts are all
    'History' and 'Philosophy' but the student is in Biomedical Engineering,
    it's a wrong-domain hit.
    """
    concepts = work.get("concepts", []) or []
    # L0 is top-level discipline
    l0 = [c["display_name"] for c in concepts if c.get("level", 99) == 0]
    return l0


def get_author_by_orcid(orcid: str) -> Optional[dict]:
    """Fetch OA author record by ORCID for high-confidence identity resolution."""
    orcid_clean = orcid.replace("https://orcid.org/", "")
    params = {
        "filter": f"orcid:{orcid_clean}",
        "select": "id,display_name,last_known_institution,works_count,cited_by_count,x_concepts",
    }
    data = _get(f"{OA_BASE}/authors", params=params)
    if not data or not data.get("results"):
        return None
    return data["results"][0]


def get_works_for_query(query: str, country_code: str = None,
                         concept_id: str = None, limit: int = 30) -> list[dict]:
    """
    Search OA works by keyword, optionally filtered by institution country and concept.
    Used for grant/paper evidence gathering.
    """
    filters = []
    if country_code:
        filters.append(f"institutions.country_code:{country_code.upper()}")
    if concept_id:
        filters.append(f"concepts.id:{concept_id}")
    # Restrict to recent work
    filters.append("publication_year:>2018")

    params = {
        "search": query,
        "per-page": limit,
        "select": "id,title,doi,publication_year,cited_by_count,concepts,authorships,host_venue",
    }
    if filters:
        params["filter"] = ",".join(filters)

    data = _get(f"{OA_BASE}/works", params=params)
    if not data:
        return []
    return data.get("results", [])


def extract_pi_from_work(work: dict) -> list[dict]:
    """
    Extract likely PI (last/corresponding author) from an OA work's authorships.

    OpenAlex marks 'is_corresponding': True for corresponding authors when available.
    Fallback: last author in the list (conventional in STEM).
    We return ALL candidate authors, letting the caller filter by citation count.
    """
    authorships = work.get("authorships", []) or []
    if not authorships:
        return []

    # Prefer corresponding author
    corresponding = [a for a in authorships if a.get("is_corresponding")]
    if corresponding:
        return [a["author"] for a in corresponding if a.get("author")]

    # Fallback: last author
    last = authorships[-1]
    author = last.get("author")
    if author:
        return [author]
    return []
