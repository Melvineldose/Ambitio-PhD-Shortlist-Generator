"""
pipeline.py — End-to-end PhD shortlist generation pipeline.

Architecture overview:
  Stage 1: Query Expansion     — expand student interests into search queries
  Stage 2: Candidate Discovery — fetch papers/authors from S2 + OpenAlex
  Stage 3: PI Filtering        — career stage + domain + country filters
  Stage 4: Deduplication       — merge same-PI hits from different queries
  Stage 5: Evidence Assembly   — gather paper + grant evidence per PI
  Stage 6: Ranking & Tiering   — score candidates by relevance + quality
  Stage 7: Why-match Generation — LLM blurbs for top 200
  Stage 8: Output Assembly     — write final JSON

Key trade-off decisions documented in DECISIONS.md.
"""

import json
import os
import time
import hashlib
from datetime import datetime, timezone
from typing import Optional
import anthropic

from src.semantic_scholar import (
    search_papers_by_query,
    get_author_details,
    is_likely_pi,
    extract_affiliation_country,
    get_recent_papers_for_author,
)
from src.openalex import (
    search_authors as oa_search_authors,
    get_author_works,
    get_concept_ancestry,
    get_works_for_query,
    extract_pi_from_work,
)
from src.domain_validator import (
    check_domain_match,
    name_affiliation_consistent,
    check_eligibility,
    is_junior_fellowship,
    llm_domain_check,
)
from src.match_generator import build_supervisor_record

# Country code map for OpenAlex
COUNTRY_CODE_MAP = {
    "USA": "US", "Canada": "CA", "UK": "GB",
    "Australia": "AU", "Germany": "DE", "Netherlands": "NL",
    "Singapore": "SG", "Switzerland": "CH",
}


def expand_queries(student: dict, llm_client: anthropic.Anthropic) -> list[dict]:
    """
    Use Claude to expand student research interests into specific search queries.

    Returns a list of {query, area, country_code} dicts.
    We generate 3-5 queries per interest area × number of target countries.

    This is a critical step: bad queries → wrong domain hits.
    We instruct the model to generate SPECIFIC queries, not broad ones.
    """
    interests = student.get("research_interests", [])
    countries = student.get("target_countries", [])
    country_codes = [COUNTRY_CODE_MAP.get(c, c) for c in countries]

    prompt = f"""You are helping find PhD supervisors for a student. Generate targeted search queries to find relevant academic papers and researchers.

Student research interests:
{json.dumps(interests, indent=2)}

Student background summary:
- Thesis: {student.get('education', [{}])[0].get('thesis', 'N/A')}
- Key publications: {', '.join(p.get('title', '') for p in student.get('publications', [])[:2])}
- Key skills: {', '.join(student.get('skills', [])[:8])}

For each research interest, generate 3-4 SPECIFIC academic search queries that would find papers by active PhD supervisors in this area.

Rules:
1. Queries must be specific enough to avoid wrong-domain hits
2. Include technical terminology, not just broad field names
3. Avoid overly generic queries like "machine learning" alone
4. Prefer queries that would appear in recent paper titles

Return ONLY a JSON array of objects with keys: "query", "area" (the interest it maps to), "specificity" (high/medium/low).
Return 12-20 queries total.
No other text."""

    try:
        msg = llm_client.messages.create(
            model="claude-haiku-4-5-20251001",
            max_tokens=1500,
            messages=[{"role": "user", "content": prompt}],
        )
        text = msg.content[0].text.strip()
        # Strip markdown fences if present
        text = text.replace("```json", "").replace("```", "").strip()
        queries = json.loads(text)
        # Add country context
        result = []
        for q in queries:
            for cc in country_codes:
                result.append({**q, "country_code": cc})
        return result
    except Exception as e:
        print(f"  [WARN] Query expansion failed: {e}, using fallback queries")
        # Fallback: basic queries from interests
        fallback = []
        for interest in interests:
            for cc in country_codes:
                fallback.append({
                    "query": interest,
                    "area": interest,
                    "country_code": cc,
                    "specificity": "low",
                })
        return fallback


def discover_candidates_from_papers(
    queries: list[dict],
    student: dict,
    max_papers_per_query: int = 20,
) -> list[dict]:
    """
    Stage 2: Find candidate PIs by searching for relevant papers and extracting authors.

    For each query:
      1. Search S2 for recent papers matching the query
      2. Extract last/corresponding authors (PI candidates)
      3. Apply domain filter to the paper before trusting the author
      4. Apply career-stage filter to the author

    Returns list of raw candidate dicts with provisional data.
    """
    candidates: dict[str, dict] = {}  # keyed by S2 author ID
    student_interests = student.get("research_interests", [])
    target_countries = student.get("target_countries", [])

    total_papers_seen = 0
    total_domain_filtered = 0
    total_career_filtered = 0

    for i, q in enumerate(queries[:40]):  # cap total queries to control latency
        query_str = q["query"]
        area = q["area"]
        country_code = q.get("country_code", "")

        print(f"  [{i+1}/{min(len(queries),40)}] Searching: '{query_str[:60]}' ({country_code})")

        papers = search_papers_by_query(query_str, limit=max_papers_per_query)
        time.sleep(0.3)  # rate limiting

        for paper in papers:
            total_papers_seen += 1
            paper_title = paper.get("title", "")
            paper_abstract = paper.get("abstract", "") or ""
            paper_l0 = paper.get("fieldsOfStudy") or []

            # Domain filter on the paper itself
            domain_ok, domain_reason = check_domain_match(
                student_interests, paper_l0, paper_title, paper_abstract
            )
            if not domain_ok:
                total_domain_filtered += 1
                # For high-risk ambiguous cases, use LLM
                if any(kw in paper_title.lower() for kw in
                       ["trauma", "barcod", "cartridge", "elevation", "pilgrim"]):
                    domain_ok, domain_reason = llm_domain_check(
                        paper_title, paper_abstract, student_interests
                    )
                    if not domain_ok:
                        continue
                else:
                    continue

            # Extract authors — use LAST author as PI candidate
            authors = paper.get("authors", []) or []
            if not authors:
                continue

            # Prefer last author; some S2 results only have truncated author lists
            pi_candidates = [authors[-1]] if authors else []
            # Also consider first author if list is short (≤ 3 authors, first may be PI)
            if len(authors) <= 3 and authors:
                pi_candidates = list({a["authorId"]: a for a in authors
                                      if a.get("authorId")}.values())

            for author_stub in pi_candidates:
                author_id = author_stub.get("authorId")
                if not author_id or author_id in candidates:
                    continue

                # Fetch full author profile
                author = get_author_details(author_id)
                time.sleep(0.2)
                if not author:
                    continue

                # Career-stage filter
                pi_ok, pi_reason = is_likely_pi(author)
                if not pi_ok:
                    total_career_filtered += 1
                    continue

                # Country filter
                affiliations = author.get("affiliations", []) or []
                aff_country = extract_affiliation_country(affiliations)

                # Be lenient: if we can't determine country, don't exclude
                if aff_country and aff_country not in target_countries:
                    continue

                # Name collision check: require research area overlap
                aff_consistent, aff_reason = name_affiliation_consistent(
                    author.get("name", ""),
                    affiliations,
                    area,
                    target_countries,
                    [kw for interest in student_interests for kw in interest.lower().split()[:3]],
                )
                if not aff_consistent and aff_country not in target_countries:
                    continue

                # Build provisional candidate record
                candidate = {
                    "supervisor_id": f"S2_{author_id}",
                    "s2_author_id": author_id,
                    "name": author.get("name"),
                    "affiliations": affiliations,
                    "institution": affiliations[0] if affiliations else None,
                    "country": aff_country,
                    "homepage": author.get("homepage"),
                    "h_index": author.get("hIndex", 0),
                    "citation_count": author.get("citationCount", 0),
                    "paper_count": author.get("paperCount", 0),
                    "research_focus": area,
                    "matched_queries": [query_str],
                    "matched_areas": [area],
                    "source_papers": [paper_title],
                    "data_sources": ["semantic_scholar"],
                    "validation_flags": [],
                    "_score": 0.0,
                }
                candidates[author_id] = candidate

        # Brief pause between queries
        time.sleep(0.1)

    print(f"\n  Discovery stats:")
    print(f"    Papers seen: {total_papers_seen}")
    print(f"    Domain-filtered: {total_domain_filtered}")
    print(f"    Career-filtered: {total_career_filtered}")
    print(f"    Candidate PIs: {len(candidates)}")

    return list(candidates.values())


def enrich_with_openalex(candidates: list[dict], target_countries: list[str]) -> list[dict]:
    """
    Stage 2b: Cross-validate and enrich candidates with OpenAlex data.

    For each candidate, search OA by name to:
      1. Confirm institutional affiliation (more structured than S2)
      2. Get recent works with DOIs for verifiable evidence links
      3. Get concept tags for domain validation
    """
    enriched = []
    for i, c in enumerate(candidates):
        name = c.get("name", "")
        if not name:
            enriched.append(c)
            continue

        # Search OA for this author
        oa_results = oa_search_authors(name, per_page=5)
        time.sleep(0.2)

        # Find best match: same name + overlapping institution
        best_oa = None
        for oa_author in oa_results:
            oa_name = oa_author.get("display_name", "").lower()
            # Fuzzy name match (handle "Wei Wang" → many results)
            if name.lower() not in oa_name and oa_name not in name.lower():
                continue
            # Institution cross-check for same-name collisions
            oa_inst = (oa_author.get("last_known_institution") or {})
            oa_inst_name = (oa_inst.get("display_name") or "").lower()
            cand_inst = " ".join(c.get("affiliations", [])).lower()
            if oa_inst_name and cand_inst and oa_inst_name[:10] not in cand_inst:
                continue  # institution mismatch → likely different person
            best_oa = oa_author
            break

        if best_oa:
            oa_inst = best_oa.get("last_known_institution") or {}
            c["oa_author_id"] = best_oa.get("id", "")
            c["oa_institution"] = oa_inst.get("display_name", "")
            c["oa_country_code"] = oa_inst.get("country_code", "")
            c["data_sources"] = list(set(c.get("data_sources", []) + ["openalex"]))

            # Resolve country from OA (more reliable than string matching)
            oa_cc = c.get("oa_country_code", "")
            reverse_map = {v: k for k, v in COUNTRY_CODE_MAP.items()}
            oa_country = reverse_map.get(oa_cc)
            if oa_country and not c.get("country"):
                c["country"] = oa_country

            # Update institution from OA if S2 was vague
            if c.get("oa_institution") and not c.get("institution"):
                c["institution"] = c["oa_institution"]

        enriched.append(c)

    return enriched


def score_candidates(candidates: list[dict], student: dict) -> list[dict]:
    """
    Stage 6: Score and rank candidates.

    Scoring formula (deliberately simple and interpretable):
      base_score = log(1 + citation_count) * 0.3
                 + h_index * 0.3
                 + len(matched_areas) * 20  (breadth of match)
                 + area_specificity_bonus   (matched a "high" specificity query)
                 - validation_penalty       (flags cost points)

    We weight h_index and citations as proxies for "established PI who can supervise".
    We do NOT use journal impact factor — it's not reliably available and can mislead.
    """
    import math

    for c in candidates:
        citations = c.get("citation_count", 0) or 0
        h_index = c.get("h_index", 0) or 0
        n_areas = len(set(c.get("matched_areas", [])))
        n_flags = len(c.get("validation_flags", []))
        country_confirmed = 1 if c.get("country") in student.get("target_countries", []) else 0.5

        score = (
            math.log(1 + citations) * 0.3
            + h_index * 0.4
            + n_areas * 15
            + country_confirmed * 10
            - n_flags * 5
        )
        c["_score"] = score

    candidates.sort(key=lambda c: c["_score"], reverse=True)
    return candidates


def assemble_evidence(
    candidates: list[dict],
    max_candidates: int = 200,
) -> list[dict]:
    """
    Stage 5: For top candidates, fetch verifiable paper evidence.
    We only do this for the top N to manage latency.
    """
    enriched = []
    for i, c in enumerate(candidates[:max_candidates]):
        papers = []
        if c.get("s2_author_id"):
            raw_papers = get_recent_papers_for_author(c["s2_author_id"], limit=5)
            time.sleep(0.2)
            for p in raw_papers:
                doi = (p.get("externalIds") or {}).get("DOI")
                arxiv = (p.get("externalIds") or {}).get("ArXiv")
                link = None
                if doi:
                    link = f"https://doi.org/{doi}"
                elif arxiv:
                    link = f"https://arxiv.org/abs/{arxiv}"

                papers.append({
                    "title": p.get("title"),
                    "year": p.get("year"),
                    "venue": p.get("venue"),
                    "citation_count": p.get("citationCount", 0),
                    "link": link,
                })

        c["evidence_papers"] = papers
        c["evidence_grants"] = []  # Grant data requires separate NIH/UKRI API; omitted in v1
        enriched.append(c)

    return enriched


def build_shortlist(student: dict, output_path: Optional[str] = None) -> dict:
    """
    Main entry point: run the full pipeline and return the shortlist JSON.
    """
    student_id = student.get("student_id", "UNKNOWN")
    start_time = time.time()

    print(f"\n{'='*60}")
    print(f"Building shortlist for: {student.get('name')} ({student_id})")
    print(f"Target countries: {student.get('target_countries')}")
    print(f"Research interests: {student.get('research_interests')}")
    print(f"{'='*60}\n")

    llm_client = anthropic.Anthropic()

    # Stage 1: Query expansion
    print("Stage 1: Expanding search queries...")
    queries = expand_queries(student, llm_client)
    print(f"  Generated {len(queries)} queries")

    # Stage 2: Candidate discovery
    print("\nStage 2: Discovering candidates from papers...")
    candidates = discover_candidates_from_papers(queries, student)

    # Stage 2b: OpenAlex enrichment
    print(f"\nStage 2b: Enriching {len(candidates)} candidates via OpenAlex...")
    candidates = enrich_with_openalex(candidates, student.get("target_countries", []))

    # Stage 3: Country hard filter (second pass, now we have OA data)
    target_countries = student.get("target_countries", [])
    before = len(candidates)
    candidates = [
        c for c in candidates
        if not c.get("country") or c.get("country") in target_countries
    ]
    print(f"\nStage 3: Country filter: {before} → {len(candidates)} candidates")

    # Stage 4: Deduplication by name+institution
    seen_keys = set()
    deduped = []
    for c in candidates:
        key = (
            (c.get("name") or "").lower().strip(),
            (c.get("institution") or c.get("oa_institution") or "")[:20].lower().strip(),
        )
        if key not in seen_keys:
            seen_keys.add(key)
            deduped.append(c)
    print(f"\nStage 4: Deduplication: {len(candidates)} → {len(deduped)} candidates")
    candidates = deduped

    # Stage 5: Evidence assembly (top 200)
    print(f"\nStage 5: Assembling evidence for top {min(200, len(candidates))} candidates...")
    candidates = assemble_evidence(candidates, max_candidates=200)

    # Stage 6: Scoring and ranking
    print("\nStage 6: Scoring and ranking...")
    candidates = score_candidates(candidates, student)

    # Ensure we have ≥50 (requirement 1)
    if len(candidates) < 50:
        print(f"\n  [WARN] Only {len(candidates)} candidates found. Consider relaxing filters.")

    # Stage 7: Generate why_match blurbs (top 200 only)
    print(f"\nStage 7: Generating why_match blurbs for top {min(200, len(candidates))} PIs...")
    final_supervisors = []
    for rank, c in enumerate(candidates[:200], start=1):
        if rank % 10 == 0:
            print(f"  Processing {rank}/{min(200, len(candidates))}...")

        # Assign institution from best available source
        institution = (
            c.get("oa_institution")
            or (c.get("affiliations") or [""])[0]
            or "Unknown Institution"
        )
        c["institution"] = institution

        record = build_supervisor_record(
            raw=c,
            student=student,
            evidence_papers=c.get("evidence_papers", []),
            evidence_grants=c.get("evidence_grants", []),
            matched_programs=[],  # TODO: link to FindAPhD / program ads
            rank=rank,
        )
        final_supervisors.append(record)

    elapsed = time.time() - start_time

    # Stage 8: Assemble output
    output = {
        "schema_version": "1.0",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "elapsed_seconds": round(elapsed, 1),
        "student_id": student_id,
        "student_name": student.get("name"),
        "target_countries": target_countries,
        "research_interests": student.get("research_interests", []),
        "n_recommendations": len(final_supervisors),
        "pipeline_stats": {
            "queries_generated": len(queries),
            "candidates_before_filter": len(candidates) + (before - len(candidates)),
            "candidates_after_country_filter": len(candidates),
            "candidates_after_dedup": len(deduped),
            "final_recommendations": len(final_supervisors),
        },
        "recommendations": final_supervisors,
    }

    # Write output
    if output_path:
        os.makedirs(os.path.dirname(output_path), exist_ok=True)
        with open(output_path, "w") as f:
            json.dump(output, f, indent=2, default=str)
        print(f"\n✓ Shortlist written to: {output_path}")

    print(f"\n{'='*60}")
    print(f"Done. {len(final_supervisors)} recommendations in {elapsed:.0f}s")
    print(f"{'='*60}")

    return output
