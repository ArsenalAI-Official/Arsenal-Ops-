"""Retention for ingested GitHub webhook payloads.

`github_webhook_events.payload` stores the full body GitHub sent. That is
deliberate — it makes a delivery replayable after a handler bug, and PR 4's
activity metrics can backfill from it — but `push` payloads carry every commit
in the push, so the column grows without bound on a busy repo.

The sweep **nulls the payload and keeps the row**. The metadata (delivery id,
event, action, status, timestamps) is what answers "did GitHub tell us about
that merge?", costs almost nothing to keep, and is the audit trail. Only the
bulky, replay-only part is dropped.

Two windows rather than one, because the two reasons to keep a payload expire
at different times:

  * **Terminal deliveries** (`processed`, `ignored`) — keep for
    `PAYLOAD_RETENTION_DAYS`. Past that the side effects are long applied and
    the payload is only useful for a backfill nobody is going to run.
  * **Failed deliveries** — keep for `FAILED_PAYLOAD_RETENTION_DAYS`, which is
    longer. A failed delivery is exactly the one someone will want to replay
    once the handler bug is fixed, so discarding it on the same schedule as a
    success would throw away the only copy of the thing that needs retrying.

Deliveries still at `received` are never pruned regardless of age: that status
means processing did not reach a terminal state, so the payload is the only
record of what was supposed to happen.

Invoked from `scripts/prune_github_webhook_payloads.py`.
"""

from __future__ import annotations

import logging
import os
import sys
from datetime import timedelta
from typing import Any

from sqlalchemy import and_, or_
from sqlalchemy.orm import Session

from time_utils import utcnow

sys.path.append("..")
from models.github_webhook_event import (
    STATUS_FAILED,
    STATUS_IGNORED,
    STATUS_PROCESSED,
    GitHubWebhookEvent,
)

logger = logging.getLogger(__name__)

# Defaults chosen so a quarter's worth of history stays replayable, which
# comfortably covers "we noticed the metrics looked wrong last month".
DEFAULT_RETENTION_DAYS = 90
DEFAULT_FAILED_RETENTION_DAYS = 180

# Rows per UPDATE. Batched so a first run against a large backlog does not hold
# one enormous transaction or lock the table for minutes.
BATCH_SIZE = 500


def _configured_days(env_var: str, default: int) -> int:
    raw = os.getenv(env_var)
    if not raw:
        return default
    try:
        days = int(raw)
    except ValueError:
        logger.warning(
            "[github-retention] %s=%r is not an integer; using %s", env_var, raw, default
        )
        return default
    if days < 1:
        logger.warning("[github-retention] %s=%s is below 1; using %s", env_var, days, default)
        return default
    return days


def retention_days() -> int:
    return _configured_days("GITHUB_PAYLOAD_RETENTION_DAYS", DEFAULT_RETENTION_DAYS)


def failed_retention_days() -> int:
    return _configured_days("GITHUB_FAILED_PAYLOAD_RETENTION_DAYS", DEFAULT_FAILED_RETENTION_DAYS)


def prune_webhook_payloads(
    db: Session,
    *,
    days: int | None = None,
    failed_days: int | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Null the `payload` of deliveries older than their retention window.

    Args:
        days: Window for terminal (processed / ignored) deliveries.
        failed_days: Longer window for failed deliveries, which are the ones
            most likely to be replayed.
        dry_run: Count what would be pruned without writing.

    Returns a summary suitable for logging or an admin response.
    """
    days = days if days is not None else retention_days()
    failed_days = failed_days if failed_days is not None else failed_retention_days()

    now = utcnow()
    terminal_cutoff = now - timedelta(days=days)
    failed_cutoff = now - timedelta(days=failed_days)

    # `received` is deliberately absent from both branches — see module docstring.
    stale = or_(
        and_(
            GitHubWebhookEvent.status.in_([STATUS_PROCESSED, STATUS_IGNORED]),
            GitHubWebhookEvent.received_at < terminal_cutoff,
        ),
        and_(
            GitHubWebhookEvent.status == STATUS_FAILED,
            GitHubWebhookEvent.received_at < failed_cutoff,
        ),
    )
    # Skip rows the sweep has already handled. Checked via the explicit marker
    # rather than `payload == {}`: JSON equality is dialect-dependent, and
    # without this every run re-selects and rewrites the same rows forever.
    not_yet_pruned = GitHubWebhookEvent.payload_pruned_at.is_(None)

    candidates = db.query(GitHubWebhookEvent.id).filter(stale, not_yet_pruned)
    ids = [row_id for (row_id,) in candidates.all()]

    if dry_run:
        logger.info("[github-retention] dry run: %s payload(s) would be pruned", len(ids))
        return {
            "pruned": 0,
            "would_prune": len(ids),
            "dry_run": True,
            "retention_days": days,
            "failed_retention_days": failed_days,
        }

    pruned = 0
    for start in range(0, len(ids), BATCH_SIZE):
        batch = ids[start : start + BATCH_SIZE]
        pruned += (
            db.query(GitHubWebhookEvent)
            .filter(GitHubWebhookEvent.id.in_(batch))
            .update(
                {
                    GitHubWebhookEvent.payload: {},
                    GitHubWebhookEvent.payload_pruned_at: now,
                },
                synchronize_session=False,
            )
        )
        db.commit()

    logger.info(
        "[github-retention] pruned %s payload(s) (terminal>%sd, failed>%sd)",
        pruned,
        days,
        failed_days,
    )
    return {
        "pruned": pruned,
        "would_prune": len(ids),
        "dry_run": False,
        "retention_days": days,
        "failed_retention_days": failed_days,
    }
