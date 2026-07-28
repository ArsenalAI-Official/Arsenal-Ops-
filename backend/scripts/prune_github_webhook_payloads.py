"""CLI entry point for the GitHub webhook payload retention sweep.

Triggered by:
  • Cron (daily is plenty — the sweep is cheap and the windows are in days)
  • Manual: `docker compose exec backend python -m scripts.prune_github_webhook_payloads`
  • Dry run: add `--dry-run` to see what would be pruned without writing

`github_webhook_events.payload` holds the full body GitHub sent, which makes a
delivery replayable but grows without bound — `push` payloads carry every commit
in the push. This nulls the payload on deliveries past their retention window
while keeping the metadata row, so the audit trail survives.

Failed deliveries get a longer window than successful ones: they are the
deliveries someone will actually want to replay once a handler bug is fixed.
Deliveries still at `received` are never pruned at any age.

Windows (both in days, override via env):
    GITHUB_PAYLOAD_RETENTION_DAYS         default 90   (processed / ignored)
    GITHUB_FAILED_PAYLOAD_RETENTION_DAYS  default 180  (failed)

Exits 0 on success, 1 if the sweep raised.
"""

from __future__ import annotations

import argparse
import logging
import os
import sys

# Allow running as `python -m scripts.prune_github_webhook_payloads` from /app
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from database import SessionLocal
from services.github_retention import prune_webhook_payloads

logging.basicConfig(
    level=os.getenv("GITHUB_RETENTION_LOG_LEVEL", "INFO"),
    format="%(asctime)s %(levelname)s [github_retention] %(message)s",
)
log = logging.getLogger("github_retention")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Report what would be pruned without writing.",
    )
    parser.add_argument(
        "--days",
        type=int,
        default=None,
        help="Override the terminal-delivery retention window, in days.",
    )
    parser.add_argument(
        "--failed-days",
        type=int,
        default=None,
        help="Override the failed-delivery retention window, in days.",
    )
    args = parser.parse_args()

    db = SessionLocal()
    try:
        result = prune_webhook_payloads(
            db,
            days=args.days,
            failed_days=args.failed_days,
            dry_run=args.dry_run,
        )
    except Exception:
        log.exception("Payload retention sweep failed.")
        return 1
    finally:
        db.close()

    if result["dry_run"]:
        log.info(
            "Dry run: %s payload(s) would be pruned (terminal>%sd, failed>%sd).",
            result["would_prune"],
            result["retention_days"],
            result["failed_retention_days"],
        )
    else:
        log.info(
            "Pruned %s payload(s) (terminal>%sd, failed>%sd).",
            result["pruned"],
            result["retention_days"],
            result["failed_retention_days"],
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
