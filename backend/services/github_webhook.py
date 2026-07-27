"""GitHub webhook verification and event dispatch.

Split from the router so the security-critical part — signature verification
— is directly unit-testable without spinning up an HTTP client.

Two rules drive the design here, and both are easy to get subtly wrong:

**Verify against raw bytes, never re-serialized JSON.** The HMAC covers the
exact body GitHub sent. `json.loads(...)` followed by `json.dumps(...)` will
reorder keys and change whitespace, producing a different digest and a
mismatch that looks like an attack. The router therefore reads
`await request.body()` and passes those bytes through untouched.

**An unset secret must fail closed.** If `GITHUB_WEBHOOK_SECRET` is missing we
cannot verify anything, so the endpoint rejects the delivery rather than
trusting it. A webhook endpoint that accepts unverified payloads is an
unauthenticated write path into the work-item table.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import os
import sys
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from time_utils import utcnow

sys.path.append("..")
from models.github_installation import GitHubInstallation
from models.github_webhook_event import (
    STATUS_FAILED,
    STATUS_IGNORED,
    STATUS_PROCESSED,
    GitHubWebhookEvent,
)

logger = logging.getLogger(__name__)

SIGNATURE_HEADER = "X-Hub-Signature-256"
_SIGNATURE_PREFIX = "sha256="

# Events we act on today. Anything else is recorded and marked ignored rather
# than dropped, so enabling a new subscription in the App settings shows up in
# the table before a handler exists for it.
HANDLED_EVENTS = frozenset(
    {
        "installation",
        "installation_repositories",
        "pull_request",
        "pull_request_review",
        "push",
        "ping",
    }
)


class WebhookVerificationError(Exception):
    """Raised when a delivery's signature is absent, malformed, or wrong.

    Carries the HTTP status the router should return: 503 when *we* are
    misconfigured (no secret) versus 401 when the *caller* failed to
    authenticate. Conflating those two makes a deploy mistake look like an
    attack in the logs.
    """

    def __init__(self, message: str, status_code: int = 401):
        super().__init__(message)
        self.status_code = status_code


def _configured_secret() -> str | None:
    secret = os.getenv("GITHUB_WEBHOOK_SECRET")
    return secret.strip() if secret else None


def is_configured() -> bool:
    """True when a webhook secret is present and verification is possible."""
    return bool(_configured_secret())


def expected_signature(raw_body: bytes, secret: str) -> str:
    """Return the `sha256=...` header value GitHub should have sent."""
    digest = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
    return f"{_SIGNATURE_PREFIX}{digest}"


def verify_signature(
    raw_body: bytes,
    signature_header: str | None,
    secret: str | None = None,
) -> None:
    """Verify a delivery's HMAC-SHA256 signature, or raise.

    Args:
        raw_body: The exact bytes of the request body. Must NOT be a
            re-serialization of the parsed JSON — see the module docstring.
        signature_header: Value of the ``X-Hub-Signature-256`` header.
        secret: Overrides the environment, for tests.

    Raises:
        WebhookVerificationError: 503 when no secret is configured; 401 when
            the header is missing, malformed, or does not match.
    """
    resolved = secret if secret is not None else _configured_secret()
    if not resolved:
        raise WebhookVerificationError(
            "GITHUB_WEBHOOK_SECRET is not set, so webhook signatures cannot be "
            "verified. Refusing the delivery rather than trusting it.",
            status_code=503,
        )

    if not signature_header:
        raise WebhookVerificationError(f"Missing {SIGNATURE_HEADER} header")

    if not signature_header.startswith(_SIGNATURE_PREFIX):
        raise WebhookVerificationError(f"{SIGNATURE_HEADER} must start with {_SIGNATURE_PREFIX!r}")

    # compare_digest, not ==, so the comparison does not leak the correct
    # prefix length through timing.
    if not hmac.compare_digest(expected_signature(raw_body, resolved), signature_header):
        raise WebhookVerificationError("Signature mismatch")


def record_delivery(
    db: Session,
    *,
    delivery_id: str,
    event: str,
    payload: dict[str, Any],
) -> GitHubWebhookEvent | None:
    """Insert a delivery row, or return None if it was already seen.

    Idempotency is enforced by the UNIQUE constraint on `delivery_id` rather
    than a SELECT-then-INSERT, which would race between two concurrent
    retries of the same delivery.
    """
    installation = payload.get("installation") or {}
    row = GitHubWebhookEvent(
        delivery_id=delivery_id,
        event=event,
        action=payload.get("action"),
        installation_id=installation.get("id"),
        payload=payload,
    )
    db.add(row)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        logger.info("[github-webhook] duplicate delivery %s ignored", delivery_id)
        return None
    db.refresh(row)
    return row


def dispatch(db: Session, row: GitHubWebhookEvent) -> None:
    """Apply a recorded delivery's side effects and mark it terminal.

    Never raises: a handler failure is recorded on the row as FAILED with the
    error text, because this runs in a background task where an exception
    would be swallowed by the event loop and lost.
    """
    try:
        if row.event in ("installation", "installation_repositories"):
            _handle_installation(db, row.payload)
            _finish(db, row, STATUS_PROCESSED)
        elif row.event == "pull_request":
            # Imported here rather than at module scope to keep the import
            # graph acyclic: github_link imports models that import database,
            # and this module is imported by the router at app startup.
            from services.github_link import handle_pull_request_event

            handle_pull_request_event(db, row.payload)
            _finish(db, row, STATUS_PROCESSED)
        elif row.event == "push":
            from services.github_activity import handle_push_event

            handle_push_event(db, row.payload)
            _finish(db, row, STATUS_PROCESSED)
        elif row.event == "pull_request_review":
            from services.github_activity import handle_pull_request_review_event

            handle_pull_request_review_event(db, row.payload)
            _finish(db, row, STATUS_PROCESSED)
        elif row.event == "ping":
            # GitHub sends `ping` once when the webhook is created. Reaching
            # here means the secret and URL are both correct.
            logger.info("[github-webhook] ping received — endpoint is live")
            _finish(db, row, STATUS_PROCESSED)
        else:
            # Recorded but unhandled — PR 3 adds pull_request/push handling.
            _finish(db, row, STATUS_IGNORED)
    except Exception as exc:
        logger.exception("[github-webhook] handler failed for delivery %s", row.delivery_id)
        db.rollback()
        _finish(db, row, STATUS_FAILED, error=str(exc))


def _finish(
    db: Session,
    row: GitHubWebhookEvent,
    status: str,
    error: str | None = None,
) -> None:
    row.status = status
    row.error = error
    row.processed_at = utcnow()
    db.commit()


def _handle_installation(db: Session, payload: dict[str, Any]) -> None:
    """Keep the local GitHubInstallation mirror in step with GitHub.

    Actions handled: created, deleted, suspend, unsuspend, new_permissions_
    accepted, and the `installation_repositories` added/removed pair (which
    only needs the repository_selection refresh).
    """
    action = payload.get("action")
    installation = payload.get("installation") or {}
    installation_id = installation.get("id")
    if not installation_id:
        logger.warning("[github-webhook] installation event with no installation id")
        return

    existing = (
        db.query(GitHubInstallation)
        .filter(GitHubInstallation.installation_id == installation_id)
        .first()
    )

    if action == "deleted":
        # The App was uninstalled. Drop the row: a later reinstall gets a new
        # installation id anyway, so keeping it would only mislead lookups.
        if existing:
            db.delete(existing)
            db.commit()
        return

    account = installation.get("account") or {}
    suspended_at = _parse_github_timestamp(installation.get("suspended_at"))

    if existing is None:
        existing = GitHubInstallation(installation_id=installation_id)
        db.add(existing)

    existing.account_login = account.get("login") or "unknown"
    existing.account_id = account.get("id") or 0
    existing.account_type = account.get("type") or "Organization"
    existing.repository_selection = installation.get("repository_selection") or "selected"
    existing.suspended_at = suspended_at
    db.commit()


def _parse_github_timestamp(raw: str | None) -> datetime | None:
    """Parse an optional ISO-8601 GitHub timestamp into naive UTC, or None."""
    if not raw:
        return None
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        logger.warning("[github-webhook] unparseable timestamp %r", raw)
        return None
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(UTC).replace(tzinfo=None)
    return parsed
