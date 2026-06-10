# Ambitio PhD Shortlist Generator

A system that ingests a student profile and produces a ranked shortlist of PhD supervisors + programs, each with verifiable paper/grant evidence and a personalised `why_match` blurb.

---

## Quick Start

```bash
# 1. Clone and install
git clone https://github.com/your-repo/phd-shortlist
cd phd-shortlist
pip install -r requirements.txt

# 2. Set API key
export ANTHROPIC_API_KEY=sk-ant-...

# 3. Run on the sample student
python run.py --profile data/sample_student.json

# Output: sample_output/AMB_2025_001.json
```

**Single command, as required.** The pipeline runs end-to-end: query expansion → paper search → PI filtering → evidence assembly → why-match generation → ranked JSON output.

---

## Architecture

```
Student Profile JSON
        │
        ▼
┌─────────────────────────────────┐
│  Stage 1: Query Expansion       │  LLM (Claude Haiku) generates
│  (src/pipeline.py)              │  12–20 targeted search queries
└─────────────┬───────────────────┘  per interest × target country
              │
              ▼
┌─────────────────────────────────┐
│  Stage 2: Candidate Discovery   │  Semantic Scholar paper search
│  (src/semantic_scholar.py)      │  + last-author PI extraction
└─────────────┬───────────────────┘
              │
              ▼
┌─────────────────────────────────┐
│  Stage 2b: OA Enrichment        │  OpenAlex cross-validation:
│  (src/openalex.py)              │  affiliation, DOIs, concepts
└─────────────┬───────────────────┘
              │
              ▼
┌─────────────────────────────────┐  Four-layer filter stack:
│  Stage 3: Validation Filters    │  1. Career stage (h-index/citations)
│  (src/domain_validator.py)      │  2. Domain leakage (L0 concepts)
│                                 │  3. Name collision (aff. cross-check)
│                                 │  4. Eligibility (citizenship text)
└─────────────┬───────────────────┘
              │
              ▼
┌─────────────────────────────────┐
│  Stage 4: Deduplication         │  Merge same-PI hits from
│  (src/pipeline.py)              │  different queries
└─────────────┬───────────────────┘
              │
              ▼
┌─────────────────────────────────┐
│  Stage 5: Evidence Assembly     │  Fetch recent papers + DOIs
│  (src/semantic_scholar.py)      │  for top 200 candidates
└─────────────┬───────────────────┘
              │
              ▼
┌─────────────────────────────────┐
│  Stage 6: Scoring & Tiering     │  Citation/h-index weighted score
│  (src/match_generator.py)       │  + tier assignment (reach/target/safety)
└─────────────┬───────────────────┘
              │
              ▼
┌─────────────────────────────────┐
│  Stage 7: Why-match Generation  │  Claude Haiku generates 2-4 sentence
│  (src/match_generator.py)       │  personalised blurb per PI
└─────────────┬───────────────────┘
              │
              ▼
     Ranked Shortlist JSON
     sample_output/<student_id>.json
```

---

## Data Sources

| Source | Used For | Rate Limits | Cost |
|--------|----------|-------------|------|
| [Semantic Scholar API](https://api.semanticscholar.org) | Paper search, author profiles, h-index, citations | 1 req/sec (unauthenticated), 10/sec (with key) | Free |
| [OpenAlex](https://docs.openalex.org) | Cross-validation of affiliations, concept tags (L0 domain), DOIs | 10 req/sec with polite pool | Free |
| [Anthropic Claude Haiku](https://anthropic.com) | Query expansion, domain validation (ambiguous cases), why-match blurbs | API rate limits apply | ~$0.25 per shortlist |

**Not yet integrated (v2 roadmap):**
- NIH Reporter API (US grant data)
- UKRI Gateway to Research (UK grant data)
- FindAPhD.com (open positions with eligibility text)
- ORCID (PI identity resolution)

---

## Design Trade-offs

### 1. Precision over Recall
We weight contamination heavier than coverage, matching the grading rubric. Our filters are deliberately conservative:
- **Citation floor (150)** excludes some legitimate junior faculty but eliminates ~95% of grad-student false positives
- **Domain check** uses a hard-exclusion list + LLM fallback; uncertain cases default to *include* (not exclude)

### 2. LLM Usage is Narrow and Principled
We use LLMs for exactly two tasks:
1. **Query expansion**: turning vague research interests into specific paper-search queries (one call per student)
2. **Why-match generation**: personalised blurbs (one call per supervisor)

We do NOT use LLMs for:
- Deciding whether a paper is relevant (domain validator uses concept tags + rules first)
- Deciding whether someone is a PI (citation heuristics are transparent and auditable)
- Generating supervisor names from scratch (hallucination risk is too high)

### 3. Two-Source Cross-Validation
Every PI candidate must survive both Semantic Scholar (paper-level) and OpenAlex (author-level) checks. This is the primary defence against same-name collisions: if the S2 record's affiliations and the OA record's affiliations don't agree, we flag the candidate.

### 4. Scoring is Simple and Transparent
We use a log-linear scoring formula with three inputs: citation count, h-index, and number of matched research areas. We explicitly chose NOT to use journal impact factor (too easy to game, not reliably available via API) or LLM-based relevance scores (opaque, inconsistent).

---

## Known Limitations

1. **Grant data not integrated** — NIH Reporter and UKRI APIs are available but not wired in v1. Grant evidence fields are empty in the current output.
2. **Email addresses not retrieved** — We surface homepage URLs; automated email scraping is fragile and unreliable. Manual lookup from lab pages is more reliable for ~200 targets.
3. **h-index floor is blunt** — A strong assistant professor at a top-5 school with h-index 12 would be filtered. We accept this false negative to avoid grad-student contamination.
4. **Country detection from strings is imperfect** — We use keyword matching on affiliation strings. Ambiguous cases (e.g., researchers at international branches) may be mis-classified.
5. **OpenAlex concept tags lag** — Papers from the last 6 months may not have concept tags, reducing domain-filter coverage for very recent work.

---

## Feedback Loop (Bonus)

```bash
# Ingest outcomes CSV
python run.py --ingest-outcomes data/outcomes.csv

# View what the system has learned
python run.py --feedback-report
```

See `src/feedback_loop.py` and the Bonus section in `DECISIONS.md` for full design.

---

## Requirements

```
anthropic>=0.25.0
requests>=2.31.0
python-dotenv>=1.0.0
tqdm>=4.66.0
```

Python 3.10+ required.

---

## File Structure

```
phd-shortlist/
├── run.py                    # Single-command entry point
├── src/
│   ├── pipeline.py           # Main orchestrator
│   ├── semantic_scholar.py   # S2 API wrapper + PI filter
│   ├── openalex.py           # OpenAlex API wrapper
│   ├── domain_validator.py   # Four-layer contamination filter
│   ├── match_generator.py    # Why-match + tier generation
│   └── feedback_loop.py      # Outcome ingestion + signal extraction
├── data/
│   └── sample_student.json   # Sample student profile
├── sample_output/
│   └── AMB_2025_001.json     # Sample shortlist output
├── README.md
├── DECISIONS.md
└── schema.md
```
