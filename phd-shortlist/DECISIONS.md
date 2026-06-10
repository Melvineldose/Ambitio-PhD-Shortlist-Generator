# DECISIONS.md — Design Trade-offs and Quality Challenges

This document explains how the system addresses the data quality challenges from Section 6, with concrete examples and the trade-offs we chose.

---

## Challenge 6.2: Career-Stage Errors (Grad Students as PIs)

**The problem:** Any first-author paper in Semantic Scholar has an associated "author" record. A PhD student who published a strong paper at MICCAI looks identical to an assistant professor — same institution affiliation, similar paper titles, sometimes even a higher h-index than junior faculty. Personal-award grants (NIH F31/F32, UKRI studentships, MSCA postdoc fellowships) compound this: they list the *awardee*, who is by definition a junior researcher.

**What we chose:**

We apply a **three-signal career filter** in `src/semantic_scholar.py:is_likely_pi()`:
1. `citationCount ≥ 150` — a PhD student rarely accumulates 150 citations before graduation, unless they published at age 20 in a foundational ML paper
2. `paperCount ≥ 8` — a 3-year PhD student typically has 3-6 papers
3. `hIndex ≥ 5` — harder to fake with a single viral paper

For grant text, we scan for junior-fellowship patterns in `src/domain_validator.py:is_junior_fellowship()`:
```python
JUNIOR_FELLOWSHIP_PATTERNS = [
    r"\bF31\b", r"\bF32\b",   # NIH pre/postdoc (awardee = junior)
    r"\bMSCA\s+(?:PF|postdoctoral\s+fellowship)\b",
    r"\bUKRI\s+studentship\b",
    r"\bDTP\b",               # Doctoral Training Partnership
    ...
]
```

**Trade-off accepted:** A strong assistant professor with h-index 12 and 140 citations — perfectly legitimate, probably at a good institution 2 years into their first job — would be filtered. We accept this false negative because the cost of surfacing a grad student to a prospective PhD student is much higher than missing one junior faculty member. The student can always email the senior PI in that lab and be redirected.

**Threshold justification:** 150 citations is approximately the 40th-percentile of active faculty in CS/engineering fields (per OpenAlex 2023 statistics). It's deliberately conservative. For a domain like history or social science, we'd lower it to 80.

---

## Challenge 6.3: Wrong-Domain Leakage from Keyword Overlap

**The problem:** This is the most insidious failure mode. The examples given are real archetypes:

| Misleading title | Student area | Actual domain |
|-----------------|--------------|---------------|
| "biodegradable plastic cartridges" | biomaterials | military ammunition |
| "high-elevation social-ecological systems" | Himalayan ecology | Pacific Northwest fire archaeology |
| "trauma-informed" therapy grants | clinical psychology | literary history (Roman antiquity) |
| "DNA barcoding" | plant biology | Hi-C chromatin single-cell |

A naive keyword search for "biomaterials + degradable" would surface the ammunition paper. A keyword search for "trauma + psychological" would surface the classics paper. **The paper titles are not lying — they contain the keywords — but the domain is completely different.**

**What we chose: A four-layer domain filter in `src/domain_validator.py`**

**Layer 1 — OpenAlex L0 concept tags:**
OpenAlex assigns hierarchical concept tags (L0 = top-level discipline). A paper gets:
- `Computer Science > Machine Learning > Self-supervised Learning` for a deep learning paper
- `History > Classical Studies > Roman History` for the trauma-in-antiquity paper

We map each student interest to expected L0 domains:
```python
AREA_TO_EXPECTED_DOMAINS = {
    "medical image": {"Computer Science", "Medicine", "Engineering"},
    "retinal": {"Medicine", "Biology"},
    ...
}
```

If a paper's L0 domains have zero overlap with expected domains *and* the title contains no keyword signal — it's flagged.

**Layer 2 — Hard-exclusion rules:**
Some cross-domain contaminations are so common we hard-code them:
```python
DOMAIN_EXCLUSION_RULES = [
    ("medical", "History"),      # trauma-in-antiquity pattern
    ("biomaterial", "Political Science"),
    ("ecology", "Political Science"),  # social-ecological → political
    ...
]
```

**Layer 3 — LLM fallback for genuinely ambiguous titles:**
For titles containing specific "danger words" (`trauma`, `barcod`, `cartridge`, `elevation`, `pilgrim`), we call Claude Haiku with the title + abstract:

```python
if any(kw in paper_title.lower() for kw in ["trauma", "barcod", "cartridge", ...]):
    domain_ok, reason = llm_domain_check(title, abstract, student_interests)
```

The LLM prompt is explicit: *"Answer ONLY: RELEVANT / NOT_RELEVANT / UNCERTAIN. Give a one-sentence reason."* This keeps costs low (~$0.001 per call) and the output deterministic.

**Concrete example:** For a biomaterials student searching "biodegradable polymers", a paper titled "Biodegradable propellant cartridges for infantry use" would:
1. Pass Layer 1 (no L0 tag in S2 for old papers)
2. Hit Layer 2 if it has a "Military Science" concept
3. Fall to Layer 3 (LLM): *"NOT_RELEVANT: This paper describes military ammunition propellants, not biomedical polymer scaffolds."*

**Trade-off accepted:** The LLM fallback adds latency (~0.5s per call) and cost. We invoke it only for the "danger word" patterns, not all papers. This is a deliberate performance/quality trade-off.

---

## Challenge 6.1: Same-Name Collisions

**The problem:** "Wei Wang" returns 847 distinct author records in Semantic Scholar. "Sharma" returns thousands. The Wei Wang who works on retinal AI at UNSW is a different person from the Wei Wang who works on polymer chemistry at MIT.

**What we chose: Three-stage identity disambiguation**

**Stage 1 — Institution cross-validation between S2 and OpenAlex:**
For every candidate found via S2, we search OpenAlex by the same name. We then check whether the institution strings overlap:
```python
if oa_inst_name and cand_inst and oa_inst_name[:10] not in cand_inst:
    continue  # institution mismatch → likely different person
```

**Stage 2 — Research area overlap:**
We require that the candidate's research area has keyword overlap with the student's interests. If Wei Wang (retinal AI) has affiliations mentioning "UNSW" and "ophthalmology" and the student is in ophthalmic AI — pass. If Wei Wang (polymer chemistry) has "MIT" and "polymer" — reject.

**Stage 3 — Country filter:**
We cross-check the detected affiliation country against target countries. Wei Wang in China is filtered if the student only targets USA/UK/Australia.

**Limitation acknowledged:** These heuristics are imperfect for researchers who recently moved institutions, or who have collaborators at many institutions. For very common names, we recommend a manual verification step for the top 10 recommendations.

---

## Challenge 6.4: Eligibility Filters in Free-Text Ads

**The problem:** "UK only", "home fees", "EU residents only" buried in PhD vacancy ads. A fully funded position for an Indian student that says "UK domestic fees covered" is *not* an international opportunity — but the title might say "Fully Funded PhD in Machine Learning".

**What we chose:**

A regex-based eligibility scanner in `src/domain_validator.py:check_eligibility()`:

```python
INELIGIBLE_PATTERNS = [
    r"\bUK\s+(?:only|national|citizen|resident)\b",
    r"\bhome\s+fees?\s+only\b",
    r"\bEU\s+(?:only|national|citizen|resident)\b",
    r"\bno\s+(?:international|overseas)\s+(?:student|applicant)s?\b",
    r"\bwork\s+authoris?ation\s+required\b",
    ...
]
```

**Conservative design:** We err on the side of flagging. If a pattern matches, we mark the position as potentially ineligible and add a `validation_flag`. We don't silently drop the position (the student might want to verify), but we surface the flag prominently.

**Limitation:** We haven't yet integrated FindAPhD.com or positions.ac.uk, so this scanner currently runs on whatever ad text we can retrieve. It's implemented and tested; it needs a positions data source to be fully effective.

---

## Scoring and Tiering Design

**Why we don't use LLM-based relevance scores:**

We experimented mentally with asking Claude "rate this PI's relevance to this student from 1-10." This has several problems:
1. **Inconsistency**: the same pair rated twice in the same conversation can return 7 and 9
2. **Sycophancy**: LLMs tend to give high scores to anyone from a prestigious institution
3. **Cost**: 200 calls × 1000 tokens each = ~$0.30 per shortlist just for scoring
4. **Opacity**: a mentor reviewing the list can't understand why PI X scored 7 vs PI Y scored 8

Instead, we use a simple, auditable formula:
```
score = log(1 + citations) × 0.3
      + h_index × 0.4
      + n_matched_areas × 15
      + country_confirmed × 10
      - n_validation_flags × 5
```

Every number is interpretable. A mentor can see that Prof. Farsiu (h=38, 6800 citations, 2 matched areas) scored higher than a safety-school PI (h=11, 650 citations) and understand exactly why.

**Tier heuristic:**
- **Reach**: h-index > 45, OR h-index > 30 at a Tier-1 institution
- **Safety**: h-index < 15 and not at a major research university
- **Target**: everything else

This maps roughly to the probability of a reply (PIs with very high h-index get hundreds of emails; PIs at smaller programs have more bandwidth).

---

## Bonus: Feedback Loop Design

See `src/feedback_loop.py` for implementation.

**The outcome signal hierarchy:**

Not all outcomes carry equal information:

| Outcome | Signal type | Action |
|---------|-------------|--------|
| `ADMIT` / `INTERVIEW` | Strong positive | Boost this PI, area, institution in future rankings |
| `POSITIVE_REPLY` | Moderate positive | Mild boost; track |
| `WRONG_PERSON` | Strong contamination | Flag this supervisor_id for manual review in all future shortlists; trigger contamination pattern analysis |
| `BOUNCE` | Contact quality | Mark email as stale; flag for reverification |
| `NOT_RECRUITING` | Timing, not quality | Don't penalise the PI; note the intake year |
| `REJECT` | Weak negative | PI probably had a full cohort; don't penalise much |
| `NO_REPLY` | Nearly no signal | ~80% baseline; don't interpret as rejection |

**Learning at three levels:**

*Level 1 — Supervisor-level:* We track a weighted outcome score per `supervisor_id`. A PI with 3 ADMIT outcomes gets a strong positive multiplier applied to their rank in future shortlists for similar students. A PI with a WRONG_PERSON outcome gets a flag added to their record so future runs highlight them for manual verification before including.

*Level 2 — Area-level:* If supervisors in "federated learning for healthcare" have a 40% positive reply rate but supervisors in "quantum computing" have 5%, we should weight the federated learning area higher for similar students. `get_area_boost()` computes this as a multiplier clamped to [0.5, 1.5].

*Level 3 — Contamination pattern analysis:* Every WRONG_PERSON event goes into `contamination_patterns`. We aggregate by institution: if 3 supervisors from Institution X have WRONG_PERSON outcomes, that's a signal our data pipeline is confusing two researchers at that institution, or the institution has a common-name problem. `generate_feedback_report()` surfaces this automatically.

**What we deliberately don't do:**

We don't remove supervisors from future shortlists based on a single WRONG_PERSON outcome. That outcome may reflect the specific student's profile mismatch, not a systematic data error. Instead, we flag-and-verify. Hard removal requires ≥ 2 WRONG_PERSON events from different students with similar profiles.

**Cold-start problem:**

With fewer than 5 outcome events for a given area or institution, we return a boost multiplier of 1.0 (no adjustment). The system only acts on data it has enough of to be meaningful. This prevents early spurious outcomes from permanently biasing the rankings.

---

## What We Would Do With More Time

1. **Integrate NIH Reporter API** for US grant evidence — this is the highest-value missing data source
2. **Add ORCID disambiguation** — ORCID provides stable PI identity across institution moves
3. **Scrape FindAPhD.com and positions.ac.uk** for open positions with eligibility text
4. **Add a mentor-in-the-loop review step** — surface top 30, collect mentor ratings, use them to calibrate the scoring weights per-domain
5. **Embeddings-based similarity** — encode student profile and PI research statements in the same embedding space; use cosine similarity as a re-ranking signal on top of the citation-based score
6. **Multi-student A/B testing** — run two scoring variants simultaneously and use outcome data to determine which variant produces better reply rates
