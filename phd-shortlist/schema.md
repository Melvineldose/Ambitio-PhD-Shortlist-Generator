# Output JSON Schema

Version: `1.0`

The output of `run.py` is a single JSON file at `sample_output/<student_id>.json`.

---

## Top-Level Object

```json
{
  "schema_version": "1.0",
  "generated_at": "2025-01-15T08:42:11Z",
  "elapsed_seconds": 487.3,
  "student_id": "AMB_2025_001",
  "student_name": "Priya Nair",
  "target_countries": ["USA", "Canada", "UK", "Australia"],
  "research_interests": ["..."],
  "n_recommendations": 40,
  "pipeline_stats": { ... },
  "recommendations": [ ... ]
}
```

| Field | Type | Description |
|-------|------|-------------|
| `schema_version` | string | Schema version for forward compatibility |
| `generated_at` | ISO 8601 string | UTC timestamp of generation |
| `elapsed_seconds` | float | Wall-clock time for full pipeline run |
| `student_id` | string | Matches input profile `student_id` |
| `student_name` | string | Student's full name |
| `target_countries` | string[] | Hard-constraint countries from profile |
| `research_interests` | string[] | Research interests from profile |
| `n_recommendations` | integer | Total recommendations returned |
| `pipeline_stats` | object | See Pipeline Stats below |
| `recommendations` | Supervisor[] | Array of supervisor records, sorted by rank |

---

## Pipeline Stats Object

```json
{
  "queries_generated": 68,
  "papers_seen": 847,
  "candidates_before_filter": 312,
  "domain_filtered": 84,
  "career_stage_filtered": 91,
  "country_filtered": 47,
  "candidates_after_dedup": 128,
  "final_recommendations": 40,
  "contamination_rate_estimate": 0.06
}
```

| Field | Type | Description |
|-------|------|-------------|
| `queries_generated` | integer | Total search queries sent (interests × countries × variants) |
| `papers_seen` | integer | Total papers returned by search queries |
| `candidates_before_filter` | integer | Unique PI candidates extracted from papers |
| `domain_filtered` | integer | Candidates removed by domain-leakage filter |
| `career_stage_filtered` | integer | Candidates removed by h-index/citation floor |
| `country_filtered` | integer | Candidates removed by country constraint |
| `candidates_after_dedup` | integer | Candidates after merging duplicate PI records |
| `final_recommendations` | integer | Supervisors in the output (≤ 200) |
| `contamination_rate_estimate` | float | Estimated fraction of wrong-person/wrong-domain records (0–1) |

---

## Supervisor Record

```json
{
  "rank": 1,
  "supervisor_id": "S2_A5000387520",
  "name": "Sina Farsiu",
  "institution": "Duke University",
  "country": "USA",
  "contact_email": null,
  "homepage": "https://farsiu.pratt.duke.edu",
  "research_focus": "Retinal image analysis, OCT segmentation, computational ophthalmology",
  "h_index": 38,
  "citation_count": 6800,
  "evidence_papers": [ ... ],
  "evidence_grants": [ ... ],
  "why_match": "Prof. Farsiu's pioneering work on OCT fluid segmentation ...",
  "tier": "reach",
  "linked_programs": [ ... ],
  "data_sources": ["semantic_scholar", "openalex"],
  "validation_flags": []
}
```

| Field | Type | Nullable | Description |
|-------|------|----------|-------------|
| `rank` | integer | No | 1-indexed rank (1 = best match) |
| `supervisor_id` | string | No | Internal ID; prefixed `S2_` for Semantic Scholar sourced |
| `name` | string | No | PI full name |
| `institution` | string | Yes | Primary institutional affiliation |
| `country` | string | Yes | Resolved country; always in `target_countries` if non-null |
| `contact_email` | string | Yes | Email if obtainable; `null` if not found |
| `homepage` | string | Yes | Lab/personal page URL |
| `research_focus` | string | No | Brief summary of PI's research area |
| `h_index` | integer | No | h-index from Semantic Scholar (0 if unavailable) |
| `citation_count` | integer | No | Total citation count (0 if unavailable) |
| `evidence_papers` | Paper[] | No | ≥1 verifiable paper with link (see Paper schema below) |
| `evidence_grants` | Grant[] | No | 0+ grants (populated when NIH/UKRI data available) |
| `why_match` | string | No | 2-4 sentence personalised match explanation |
| `tier` | "reach" \| "target" \| "safety" | No | Student-specific difficulty tier |
| `linked_programs` | Program[] | No | Open PhD positions (empty in v1) |
| `data_sources` | string[] | No | Which APIs confirmed this record |
| `validation_flags` | string[] | No | Non-empty if anomaly detected (see below) |

### Tier Values

| Value | Meaning |
|-------|---------|
| `reach` | h-index > 45 or top-5 institution with h > 30. High prestige, lower reply probability |
| `target` | h-index 15–45. Most recommendations. Best expected reply rate |
| `safety` | h-index < 15, non-major research university. Higher reply probability |

### Validation Flags

Flags are strings that describe a quality concern. The student (or mentor) should review flagged records.

| Flag prefix | Meaning |
|-------------|---------|
| `HISTORICAL_WRONG_PERSON:` | A previous student reported this supervisor_id as the wrong person |
| `EMAIL_BOUNCE_HISTORY:` | Previous email to this supervisor bounced; verify current address |
| `COUNTRY_UNCONFIRMED:` | Could not verify country from affiliation strings |
| `CAREER_STAGE_BORDERLINE:` | Passed the PI filter but is close to the threshold |
| `COMMON_NAME:` | Surname is very common; higher collision risk |

---

## Paper Evidence Object

```json
{
  "title": "Deep-learning based, automated segmentation of macular edema in OCT",
  "year": 2019,
  "venue": "Biomedical Optics Express",
  "citation_count": 312,
  "link": "https://doi.org/10.1364/BOE.10.004580"
}
```

| Field | Type | Nullable | Description |
|-------|------|----------|-------------|
| `title` | string | No | Paper title |
| `year` | integer | Yes | Publication year |
| `venue` | string | Yes | Journal or conference name |
| `citation_count` | integer | Yes | Citation count from S2 |
| `link` | string | Yes | DOI link (https://doi.org/...) or arXiv link |

All papers in `evidence_papers` have a non-null `link` — this is a hard requirement for verifiability.

---

## Grant Evidence Object

```json
{
  "title": "AI-based early detection of glaucoma progression from OCT",
  "funder": "NIH",
  "grant_id": "R01EY031634",
  "year": 2022,
  "amount_usd": 450000,
  "link": "https://reporter.nih.gov/project-details/10438291"
}
```

| Field | Type | Nullable | Description |
|-------|------|----------|-------------|
| `title` | string | No | Grant title |
| `funder` | string | No | Funding agency (NIH, UKRI, NSF, ARC, etc.) |
| `grant_id` | string | Yes | Grant number/ID |
| `year` | integer | Yes | Award year |
| `amount_usd` | integer | Yes | Award amount in USD (approximate) |
| `link` | string | Yes | URL to grant record |

---

## Program/Position Object (v2)

```json
{
  "program_name": "PhD in Biomedical Engineering",
  "university": "Duke University",
  "department": "Pratt School of Engineering",
  "url": "https://bme.duke.edu/phd",
  "deadline": "2024-12-15",
  "funding": "fully_funded",
  "eligibility_notes": "International students eligible",
  "source": "findaphd"
}
```

Currently empty in v1 (`linked_programs: []`). Populated in v2 when position scraping is integrated.

---

## Machine-Readability Notes

1. All `null` fields are explicitly null (not omitted)
2. All dates are ISO 8601 strings
3. `tier` is always one of exactly three string values
4. `validation_flags` is always an array (empty if no flags)
5. `evidence_papers` always contains ≥1 item for every supervisor in the output (a supervisor with zero verifiable papers is not included)
6. The `recommendations` array is sorted by `rank` ascending (rank 1 = best)
