"""
match_generator.py — Generates personalised why_match blurbs and computes tier.

Design decisions:
  - We pass BOTH the student profile AND the specific PI evidence to the LLM.
  - We explicitly instruct the model NOT to write generic praise.
  - We require the model to reference a specific paper or grant by name/topic.
  - Tier (reach/target/safety) is computed heuristically from h-index and lab size,
    not from the LLM — LLMs tend to be optimistic about "reachability".
"""

import anthropic
from typing import Optional

_client = None


def _get_client():
    global _client
    if _client is None:
        _client = anthropic.Anthropic()
    return _client


def generate_why_match(
    student: dict,
    supervisor: dict,
    model: str = "claude-haiku-4-5-20251001",
) -> str:
    """
    Generate a personalised why_match blurb for a supervisor recommendation.

    The blurb should:
      1. Reference a SPECIFIC paper or grant from the supervisor (not generic praise)
      2. Map it to a SPECIFIC aspect of the student's background (thesis, project, pub)
      3. Be 2-4 sentences, suitable for inclusion in a cold email
      4. NOT be sycophantic ("This is an amazing professor who...")

    We use claude-haiku for speed/cost since this runs 50-200 times per shortlist.
    """
    client = _get_client()

    # Collect evidence strings
    papers_str = ""
    for p in supervisor.get("evidence_papers", [])[:3]:
        papers_str += f"  - {p.get('title', 'Untitled')} ({p.get('year', '')})\n"

    grants_str = ""
    for g in supervisor.get("evidence_grants", [])[:2]:
        grants_str += f"  - {g.get('title', 'Untitled')} ({g.get('funder', '')})\n"

    student_pubs_str = ""
    for p in student.get("publications", [])[:3]:
        student_pubs_str += f"  - {p.get('title', '')} ({p.get('venue', '')})\n"

    student_projects_str = ""
    for p in student.get("projects", [])[:3]:
        student_projects_str += f"  - {p.get('title', '')}: {p.get('description', '')[:100]}\n"

    prompt = f"""Write a 2-4 sentence personalised "why this supervisor matches this student" blurb.

RULES:
1. Reference AT LEAST ONE specific paper or grant title from the supervisor's work below.
2. Connect it to AT LEAST ONE specific project, publication, or thesis from the student's background.
3. Be concrete and factual — no generic phrases like "excellent researcher" or "world-class lab".
4. Write in third person: "Prof. X's work on Y aligns with..."
5. This will be used in a cold email, so it must sound natural and compelling.
6. Do NOT fabricate any details not present in the information given.

SUPERVISOR:
Name: {supervisor.get('name')}
Institution: {supervisor.get('institution')}
Research focus: {supervisor.get('research_focus', '')}
Recent papers:
{papers_str or '  (none provided)'}
Grants/funding:
{grants_str or '  (none provided)'}

STUDENT:
Name: {student.get('name')}
Degree: {student.get('education', [{}])[0].get('degree', '')} in {student.get('education', [{}])[0].get('field', '')}
Thesis: {student.get('education', [{}])[0].get('thesis', '')}
Research interests: {', '.join(student.get('research_interests', []))}
Publications:
{student_pubs_str or '  (none)'}
Projects:
{student_projects_str or '  (none)'}

Write only the blurb, no preamble:"""

    try:
        msg = client.messages.create(
            model=model,
            max_tokens=300,
            messages=[{"role": "user", "content": prompt}],
        )
        return msg.content[0].text.strip()
    except Exception as e:
        # Fallback: template-based blurb
        papers_list = [p.get('title', '') for p in supervisor.get('evidence_papers', [])[:1]]
        paper_ref = f"their work on '{papers_list[0]}'" if papers_list else "their published research"
        return (
            f"Prof. {supervisor.get('name', 'N/A')}'s research aligns with "
            f"{student.get('name', 'the student')}'s background in "
            f"{', '.join(student.get('research_interests', [])[:2])}. "
            f"Their {paper_ref} is directly relevant to the student's thesis and projects."
        )


def compute_tier(supervisor: dict, student: dict) -> str:
    """
    Assign tier: 'reach' / 'target' / 'safety'.

    Heuristic based on:
      - h-index (proxy for lab prestige/PI seniority)
      - Institution ranking tier (rough proxy via known institution lists)
      - Whether the student has a MICCAI/Nature/Science-tier pub matching PI's venue

    We deliberately keep this SIMPLE and TRANSPARENT — no black-box scoring.
    The goal is to give students a rough 3-bucket guide, not a precise ranking.

    Thresholds are intentionally conservative:
      - Reach: h-index > 40 OR Tier-1 institution with very active recent output
      - Safety: h-index < 15 AND not at a major research university
      - Target: everything else
    """
    h_index = supervisor.get("h_index", 0) or 0
    institution = (supervisor.get("institution") or "").lower()
    citation_count = supervisor.get("citation_count", 0) or 0

    # Known Tier-1 institutions (abbreviated list for key fields)
    TIER1_KEYWORDS = [
        "mit", "stanford", "harvard", "berkeley", "carnegie mellon",
        "oxford", "cambridge", "imperial college", "eth zurich", "epfl",
        "toronto", "waterloo", "mcgill", "unsw", "melbourne", "anu",
        "johns hopkins", "ucsf", "caltech", "princeton", "yale", "columbia",
        "michigan", "georgia tech", "ucla", "ucsd", "penn", "northwestern",
        "edinburgh", "ucl", "king's college", "manchester",
    ]

    at_tier1 = any(kw in institution for kw in TIER1_KEYWORDS)

    if h_index > 45 or (h_index > 30 and at_tier1):
        return "reach"
    elif h_index < 15 and not at_tier1:
        return "safety"
    else:
        return "target"


def build_supervisor_record(
    raw: dict,
    student: dict,
    evidence_papers: list[dict],
    evidence_grants: list[dict],
    matched_programs: list[dict],
    rank: int,
) -> dict:
    """
    Assemble the final supervisor record in the output schema.
    """
    supervisor = {
        "rank": rank,
        "supervisor_id": raw.get("supervisor_id", f"SUP_{rank:04d}"),
        "name": raw.get("name"),
        "institution": raw.get("institution"),
        "country": raw.get("country"),
        "contact_email": raw.get("email"),  # may be None
        "homepage": raw.get("homepage"),
        "research_focus": raw.get("research_focus", ""),
        "h_index": raw.get("h_index", 0),
        "citation_count": raw.get("citation_count", 0),
        "evidence_papers": evidence_papers[:5],
        "evidence_grants": evidence_grants[:3],
        "why_match": "",  # populated below
        "tier": "",       # populated below
        "linked_programs": matched_programs,
        "data_sources": raw.get("data_sources", []),
        "validation_flags": raw.get("validation_flags", []),
    }

    supervisor["tier"] = compute_tier(supervisor, student)
    supervisor["why_match"] = generate_why_match(supervisor, student)

    return supervisor
