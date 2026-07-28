"""GitHubWebhookEvent model — one row per webhook delivery received.

Serves three purposes, in order of importance:

1. **Idempotency.** GitHub retries deliveries and will happily send the same
   event twice. `delivery_id` (the `X-GitHub-Delivery` UUID) is UNIQUE, so a
   replay collides on insert and is dropped instead of double-applying a
   status transition or double-counting a commit.

2. **Replay / backfill.** The raw payload is kept so a handler bug can be
   fixed and the affected deliveries re-run without asking GitHub to resend
   (it only retries on delivery failure, not on our logic errors). PR 4's
   activity metrics also backfill from these rows.

3. **Forensics.** "Did GitHub actually tell us about that merge?" is
   otherwise unanswerable.

Retention caveat: `payload` is unbounded JSON and `push` events on a busy
repo carry every commit in the push. This table therefore grows without
limit and wants a retention sweep — drop `payload` (keeping the metadata
row) past ~90 days. That sweep is deliberately NOT implemented here; it
needs a decision on how far back backfill should stay possible.
"""

import sys
from datetime import datetime
from typing import Any

from sqlalchemy import JSON, BigInteger, DateTime, Index, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from time_utils import utcnow

sys.path.append("..")
from database import Base

# Terminal states for a delivery. Kept as plain strings rather than an enum so
# an unrecognised value from a future handler cannot break ingestion.
STATUS_RECEIVED = "received"
STATUS_PROCESSED = "processed"
STATUS_IGNORED = "ignored"
STATUS_FAILED = "failed"


class GitHubWebhookEvent(Base):
    __tablename__ = "github_webhook_events"

    id: Mapped[int] = mapped_column(primary_key=True, index=True)

    # GitHub's per-delivery UUID from the X-GitHub-Delivery header. UNIQUE is
    # the whole idempotency mechanism — see the module docstring.
    delivery_id: Mapped[str] = mapped_column(String(64), unique=True, index=True)

    # X-GitHub-Event, e.g. "pull_request", "push", "installation".
    event: Mapped[str] = mapped_column(String(64), index=True)
    # payload["action"] where the event has one, e.g. "opened", "synchronize".
    # Null for events like `push` that carry no action.
    action: Mapped[str | None] = mapped_column(String(64))

    # Which installation the delivery came from. Null for App-level events
    # (e.g. `ping`) that arrive before any installation exists.
    installation_id: Mapped[int | None] = mapped_column(BigInteger, index=True)

    # Full raw payload as sent by GitHub. See the retention caveat above.
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)

    status: Mapped[str] = mapped_column(String(16), default=STATUS_RECEIVED, index=True)
    # Populated when status is FAILED. Text, not String(n): tracebacks and
    # GitHub error bodies routinely exceed any bound worth picking.
    error: Mapped[str | None] = mapped_column(Text)

    received_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    processed_at: Mapped[datetime | None] = mapped_column(DateTime)
    # Set by the retention sweep when `payload` was emptied. An explicit marker
    # rather than inferring it from `payload == {}`: JSON equality is
    # dialect-dependent, and without it every sweep re-selects and rewrites the
    # same already-pruned rows forever. Doubles as forensics — "when did this
    # payload get dropped?" is otherwise unanswerable.
    payload_pruned_at: Mapped[datetime | None] = mapped_column(DateTime, index=True)

    __table_args__ = (
        # Supports the "what happened to this repo lately" and retry-sweep
        # queries, both of which filter by event and order by arrival.
        Index("idx_github_webhook_event_received", "event", "received_at"),
        Index("idx_github_webhook_status", "status", "received_at"),
    )

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "delivery_id": self.delivery_id,
            "event": self.event,
            "action": self.action,
            "installation_id": self.installation_id,
            "status": self.status,
            "error": self.error,
            "received_at": self.received_at.isoformat() if self.received_at else None,
            "processed_at": self.processed_at.isoformat() if self.processed_at else None,
        }

    def __repr__(self) -> str:
        return (
            f"<GitHubWebhookEvent delivery_id={self.delivery_id!r} "
            f"event={self.event!r} action={self.action!r} status={self.status!r}>"
        )
