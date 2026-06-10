#!/usr/bin/env python3
"""
run.py — Single-command entry point for the PhD shortlist pipeline.

Usage:
    python run.py --profile data/sample_student.json
    python run.py --profile data/sample_student.json --output sample_output/my_student.json
    python run.py --ingest-outcomes data/outcomes.csv    # feedback loop mode
    python run.py --feedback-report                     # view what the system has learned
"""

import argparse
import json
import os
import sys

# Load .env if present (silently, no error if missing)
try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass


def run_shortlist(profile_path: str, output_path: str = None):
    """Run the full shortlist pipeline."""
    with open(profile_path) as f:
        student = json.load(f)

    student_id = student.get("student_id", "unknown")
    if not output_path:
        output_path = f"sample_output/{student_id}.json"

    from src.pipeline import build_shortlist
    result = build_shortlist(student, output_path=output_path)
    return result


def run_feedback_ingest(csv_path: str):
    """Ingest outcomes CSV into the feedback store."""
    from src.feedback_loop import FeedbackStore, ingest_outcomes_csv

    store = FeedbackStore()
    summary = ingest_outcomes_csv(csv_path, store)

    print("Outcomes ingested:")
    for outcome, count in sorted(summary.items()):
        print(f"  {outcome}: {count}")
    print(f"\nFeedback store updated at: {store.store_path}")


def run_feedback_report():
    """Print the feedback loop report."""
    from src.feedback_loop import FeedbackStore, generate_feedback_report

    store = FeedbackStore()
    report = generate_feedback_report(store)
    print(report)


def main():
    parser = argparse.ArgumentParser(
        description="Ambitio PhD Shortlist Generator",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  # Generate shortlist for a student profile
  python run.py --profile data/sample_student.json

  # Specify custom output path
  python run.py --profile data/sample_student.json --output sample_output/priya.json

  # Ingest email outcome data to improve future shortlists
  python run.py --ingest-outcomes data/outcomes.csv

  # View what the feedback loop has learned
  python run.py --feedback-report
        """
    )

    parser.add_argument(
        "--profile",
        type=str,
        help="Path to student profile JSON",
    )
    parser.add_argument(
        "--output",
        type=str,
        default=None,
        help="Output path for shortlist JSON (default: sample_output/<student_id>.json)",
    )
    parser.add_argument(
        "--ingest-outcomes",
        type=str,
        metavar="CSV_PATH",
        help="Ingest email outcomes CSV to improve future shortlists",
    )
    parser.add_argument(
        "--feedback-report",
        action="store_true",
        help="Print feedback loop report",
    )

    args = parser.parse_args()

    # Validate environment
    if not os.environ.get("ANTHROPIC_API_KEY"):
        print("ERROR: ANTHROPIC_API_KEY not set.")
        print("  Set it via: export ANTHROPIC_API_KEY=sk-ant-...")
        print("  Or copy .env.example to .env and fill in your key.")
        sys.exit(1)

    if args.ingest_outcomes:
        if not os.path.exists(args.ingest_outcomes):
            print(f"ERROR: CSV file not found: {args.ingest_outcomes}")
            sys.exit(1)
        run_feedback_ingest(args.ingest_outcomes)

    elif args.feedback_report:
        run_feedback_report()

    elif args.profile:
        if not os.path.exists(args.profile):
            print(f"ERROR: Profile file not found: {args.profile}")
            sys.exit(1)
        run_shortlist(args.profile, args.output)

    else:
        parser.print_help()
        sys.exit(1)


if __name__ == "__main__":
    main()
