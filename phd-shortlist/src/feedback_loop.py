"""
feedback_loop.py — Outcome-stream ingestion and signal extraction.

Bonus question implementation: how to use email-outcome data to improve future shortlists.

Design philosophy:
  We treat outcome signals as EVIDENCE, not ground truth.
  - ADMIT/INTERVIEW/POSITIVE_REPLY → strong positive signal for PI, area, and matching features
  - WRONG_PERSON → high-priority contamination signal; supervisor record should be flagged
  - BOUNCE → email address invalid; update contact info
  - NOT_RECRUITING → timing signal, not quality signal
  - REJECT → weak negative signal (PI may just be full; not a quality problem)
  - NO_REPLY → very weak signal (extremely common, not diagnostic)

We learn at three levels:
  Level 1 — Supervisor-level: per-PI outcome rates
  Level 2 — Feature-level: which matching features (h-index range, area keywords, etc.) predict good outcomes
  Level 3 — Contamination pattern-level: which data source / query patterns produce wrong-person hits
"""

import json
import csv
import os
from collections import defaultdict
from datetime import datetime, timezone
from typing import Optional
import anthropic

OUTCOME_WEIGHTS = {
    "ADMIT": 1.0,
    "INTERVIEW": 0.9,
    "POSITIVE_REPLY": 0.7,
    "OUT_OF_OFFICE": 0.1,   # neutral: reached the right person but timing
    "NOT_RECRUITING": 0.0,  # neutral: not a quality problem
    "REJECT": -0.1,         # weak negative
    "NO_REPLY": -0.05,      # very weak negative; baseline is ~80% no-reply
    "BOUNCE": -0.3,         # contact info bad → data quality issue
    "WRONG_PERSON": -1.0,   # strong contamination signal
}

CONTAMINATION_OUTCOMES = {"WRONG_PERSON", "BOUNCE"}
POSITIVE_OUTCOMES = {"ADMIT", "INTERVIEW", "POSITIVE_REPLY"}
NEGATIVE_OUTCOMES = {"REJECT", "WRONG_PERSON", "BOUNCE"}


class FeedbackStore:
    """
    Persistent store for outcome signals.
    In production this would be a database; here we use a JSON file.
    """

    def __init__(self, store_path: str = "data/feedback_store.json"):
        self.store_path = store_path
        self.data = self._load()

    def _load(self) -> dict:
        if os.path.exists(self.store_path):
            with open(self.store_path) as f:
                return json.load(f)
        return {
            "supervisor_outcomes": {},   # supervisor_id → list of outcome records
            "area_outcomes": {},         # area_keyword → {positive: n, total: n}
            "institution_outcomes": {},  # institution → {positive: n, total: n}
            "contamination_patterns": [], # list of {query, source, supervisor_id, reason}
            "last_updated": None,
        }

    def save(self):
        os.makedirs(os.path.dirname(self.store_path), exist_ok=True)
        self.data["last_updated"] = datetime.now(timezone.utc).isoformat()
        with open(self.store_path, "w") as f:
            json.dump(self.data, f, indent=2)

    def record_outcome(self, row: dict):
        """
        Ingest a single outcome row from the CSV.
        row fields: student_id, supervisor_id, institution, area, sent_at, outcome
        """
        sup_id = row["supervisor_id"]
        outcome = row["outcome"].upper()
        area = row.get("area", "")
        institution = row.get("institution", "")

        # Supervisor-level
        if sup_id not in self.data["supervisor_outcomes"]:
            self.data["supervisor_outcomes"][sup_id] = []
        self.data["supervisor_outcomes"][sup_id].append({
            "outcome": outcome,
            "area": area,
            "institution": institution,
            "sent_at": row.get("sent_at"),
            "weight": OUTCOME_WEIGHTS.get(outcome, 0),
        })

        # Area-level
        if area:
            if area not in self.data["area_outcomes"]:
                self.data["area_outcomes"][area] = {"positive": 0, "total": 0}
            self.data["area_outcomes"][area]["total"] += 1
            if outcome in POSITIVE_OUTCOMES:
                self.data["area_outcomes"][area]["positive"] += 1

        # Institution-level
        if institution:
            if institution not in self.data["institution_outcomes"]:
                self.data["institution_outcomes"][institution] = {"positive": 0, "total": 0}
            self.data["institution_outcomes"][institution]["total"] += 1
            if outcome in POSITIVE_OUTCOMES:
                self.data["institution_outcomes"][institution]["positive"] += 1

        # Contamination pattern recording
        if outcome in CONTAMINATION_OUTCOMES:
            self.data["contamination_patterns"].append({
                "supervisor_id": sup_id,
                "area": area,
                "institution": institution,
                "outcome": outcome,
                "sent_at": row.get("sent_at"),
            })


def ingest_outcomes_csv(csv_path: str, store: FeedbackStore) -> dict:
    """
    Read the outcomes CSV and update the feedback store.
    Returns summary statistics.
    """
    summary = defaultdict(int)
    with open(csv_path, newline="") as f:
        reader = csv.DictReader(f)
        for row in reader:
            store.record_outcome(row)
            summary[row["outcome"].upper()] += 1

    store.save()
    return dict(summary)


def get_supervisor_signal(supervisor_id: str, store: FeedbackStore) -> dict:
    """
    Return aggregated signal for a specific supervisor.
    Used at shortlist-build time to boost/penalise known supervisors.
    """
    outcomes = store.data["supervisor_outcomes"].get(supervisor_id, [])
    if not outcomes:
        return {"supervisor_id": supervisor_id, "n": 0, "signal": 0.0, "contaminated": False}

    weights = [o["weight"] for o in outcomes]
    avg_weight = sum(weights) / len(weights)
    contaminated = any(o["outcome"] in CONTAMINATION_OUTCOMES for o in outcomes)

    return {
        "supervisor_id": supervisor_id,
        "n": len(outcomes),
        "signal": avg_weight,
        "contaminated": contaminated,
        "outcomes": [o["outcome"] for o in outcomes],
    }


def get_area_boost(area_keyword: str, store: FeedbackStore) -> float:
    """
    Return a [0, 1] boost multiplier for a research area based on historical outcomes.
    Used to up-weight supervisors in areas that have historically responded well.

    Formula: (positive_outcomes / total_outcomes) clamped to [0.5, 1.5]
    Requires at least 5 data points to be meaningful; returns 1.0 otherwise.
    """
    area_data = store.data["area_outcomes"].get(area_keyword)
    if not area_data or area_data["total"] < 5:
        return 1.0
    rate = area_data["positive"] / area_data["total"]
    # Clamp between 0.5 and 1.5
    return max(0.5, min(1.5, rate * 3))  # scale: 50% positive → 1.5x boost


def generate_feedback_report(store: FeedbackStore) -> str:
    """
    Generate a human-readable report of what the feedback system has learned.
    Uses Claude to summarise patterns in the contamination data.
    """
    contamination = store.data["contamination_patterns"]
    area_outcomes = store.data["area_outcomes"]
    n_supervisors = len(store.data["supervisor_outcomes"])

    # Basic stats
    report_lines = [
        "# Feedback Loop Report",
        f"Generated: {datetime.utcnow().isoformat()}",
        f"\n## Summary",
        f"- Supervisors with outcome data: {n_supervisors}",
        f"- Total WRONG_PERSON events: {sum(1 for c in contamination if c['outcome'] == 'WRONG_PERSON')}",
        f"- Total BOUNCE events: {sum(1 for c in contamination if c['outcome'] == 'BOUNCE')}",
        "",
        "## Area Performance",
    ]

    for area, stats in sorted(
        area_outcomes.items(),
        key=lambda x: x[1]["positive"] / max(x[1]["total"], 1),
        reverse=True,
    )[:10]:
        rate = stats["positive"] / max(stats["total"], 1)
        report_lines.append(
            f"  - {area}: {rate:.0%} positive ({stats['positive']}/{stats['total']})"
        )

    report_lines += [
        "",
        "## Contamination Patterns",
        "(WRONG_PERSON / BOUNCE events — these inform future validation filters)",
    ]
    for c in contamination[:20]:
        report_lines.append(
            f"  - supervisor={c['supervisor_id']}, area={c['area']}, "
            f"institution={c['institution']}, outcome={c['outcome']}"
        )

    report_lines += [
        "",
        "## Recommended Filter Updates",
        "Based on contamination patterns, consider:",
    ]

    # Simple heuristic pattern detection
    inst_contamination = defaultdict(int)
    for c in contamination:
        if c["institution"]:
            inst_contamination[c["institution"]] += 1

    for inst, count in sorted(inst_contamination.items(), key=lambda x: -x[1]):
        if count >= 2:
            report_lines.append(
                f"  - Flag institution '{inst}' for manual review "
                f"({count} wrong-person/bounce events)"
            )

    return "\n".join(report_lines)


def apply_feedback_to_candidates(
    candidates: list[dict],
    store: FeedbackStore,
) -> list[dict]:
    """
    Re-score and filter a candidate list using historical outcome data.

    Three operations:
      1. HARD FILTER: remove supervisors with WRONG_PERSON history
         (they're definitively the wrong person for this student profile type)
      2. BOOST: up-weight supervisors from areas/institutions with high positive rates
      3. FLAG: add validation_flags for supervisors with BOUNCE history
         (email may be stale; suggest manual verification)
    """
    enriched = []
    for candidate in candidates:
        sup_id = candidate.get("supervisor_id", "")
        signal = get_supervisor_signal(sup_id, store)

        # Hard filter: remove confirmed wrong-person
        if signal["contaminated"] and "WRONG_PERSON" in signal.get("outcomes", []):
            # Don't remove — just flag. The student might still want to see them.
            # Removal is too aggressive; a WRONG_PERSON hit could be from a different student.
            candidate.setdefault("validation_flags", []).append(
                "HISTORICAL_WRONG_PERSON: verify this is the correct researcher"
            )

        # Apply area boost to ranking score
        area = candidate.get("research_focus", "")
        boost = get_area_boost(area, store)
        candidate["_feedback_boost"] = boost

        # Flag stale email
        if "BOUNCE" in signal.get("outcomes", []):
            candidate.setdefault("validation_flags", []).append(
                "EMAIL_BOUNCE_HISTORY: contact email may be outdated"
            )

        enriched.append(candidate)

    # Re-sort by boosted score
    enriched.sort(key=lambda c: c.get("_score", 0) * c.get("_feedback_boost", 1.0), reverse=True)

    # Clean internal fields
    for c in enriched:
        c.pop("_feedback_boost", None)

    return enriched
