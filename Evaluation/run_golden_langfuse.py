#!/usr/bin/env python
"""Golden evaluation -> Langfuse, from a terminal or CI (the same pipeline as the Langfuse button).

Usage::

    # Sync the golden dataset, evaluate the newest pipeline run and publish the scores
    python Evaluation/run_golden_langfuse.py

    # A specific run under artifacts/runs/
    python Evaluation/run_golden_langfuse.py --run-id 9e373b46748a80c11cc0949128b4e228

    # Publish a report that was already produced, without judging again
    python Evaluation/run_golden_langfuse.py --report Evaluation/run_evaluations/<run_id>/run_evaluation_report.json

    # Only upload / update the golden dataset in Langfuse
    python Evaluation/run_golden_langfuse.py --sync-only
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend" / "src"))

from edrak.evaluation import golden_langfuse  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--run-id", default="latest", help="Folder name under artifacts/runs (default: newest run).")
    p.add_argument("--report", help="Publish this run_evaluation_report.json instead of evaluating.")
    p.add_argument("--reuse-report", action="store_true",
                   help="If the run already has a report under Evaluation/run_evaluations, publish it as is.")
    p.add_argument("--resume-from", help="Resume an interrupted evaluation from this worker or stage.")
    p.add_argument("--sync-only", action="store_true", help="Only create/update the Langfuse golden dataset.")
    p.add_argument("--trigger", default="manual", help="Label stored on the experiment (manual, ci, scheduled).")
    args = p.parse_args(argv)

    if args.sync_only:
        count = golden_langfuse.sync_golden_dataset(golden_langfuse.get_client())
        print(f"Synced {count} items to Langfuse dataset {golden_langfuse.DATASET_NAME}")
        return 0

    result = golden_langfuse.run_pipeline(
        run_id=args.run_id,
        report_path=Path(args.report) if args.report else None,
        reuse_report=args.reuse_report,
        resume_from=args.resume_from,
        trigger=args.trigger,
    )
    print(json.dumps(result, indent=2, default=str))
    return 1 if result.get("report_errors") else 0


if __name__ == "__main__":
    raise SystemExit(main())
