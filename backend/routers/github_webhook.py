"""Inbound GitHub webhook receiver.

Deliberately unauthenticated in the Arsenal sense — GitHub has no Arsenal
session — and authenticated instead by the HMAC signature on every delivery.
This mirrors `routers/workforce.py`'s `callback_router`, the other endpoint
that a third party calls directly.

Shape of the handler, and why:

  1. `async def` + `await request.body()`. The signature covers the exact
     bytes GitHub sent, so the raw body has to be read before anything
     parses it. A sync endpoint cannot await the body.
  2. Verify, then parse. An invalid signature is rejected before the payload
     is trusted enough to deserialize.
  3. Return 202 and do the work in a background task. GitHub times a delivery
     out after 10 seconds and retries, so the response must not wait on DB
     writes. The background task opens its own `SessionLocal()` because the
     request-scoped session from `get_db` is closed once the response is
     sent — same pattern as the calendar sync endpoint.

Because no DB work happens in the async handler, the event loop is never
blocked by the sync SQLAlchemy calls the rest of this codebase uses.
"""

from __future__ import annotations

import json
import logging
import sys

from fastapi import APIRouter, BackgroundTasks, HTTPException, Request
from pydantic import BaseModel

sys.path.append("..")
from database import SessionLocal
from services.github_webhook import (
    SIGNATURE_HEADER,
    WebhookVerificationError,
    dispatch,
    record_delivery,
    verify_signature,
)

logger = logging.getLogger(__name__)

webhook_router = APIRouter(prefix="/api/webhooks/github", tags=["github"])


class WebhookAck(BaseModel):
    """Acknowledgement returned to GitHub.

    GitHub ignores the body entirely and only looks at the status code; this
    exists so the response is self-describing when a human replays a delivery
    from the App's "Recent Deliveries" tab.
    """

    accepted: bool
    event: str
    delivery_id: str


@webhook_router.post("", status_code=202, response_model=WebhookAck)
async def receive_github_webhook(
    request: Request,
    background_tasks: BackgroundTasks,
) -> WebhookAck:
    """Accept a GitHub webhook delivery.

    Returns 202 as soon as the signature checks out. Duplicate deliveries also
    return 202 — the dedupe happens in the background task, and telling GitHub
    "already had it" would be indistinguishable from success to GitHub anyway.
    """
    raw_body = await request.body()

    event = request.headers.get("X-GitHub-Event")
    delivery_id = request.headers.get("X-GitHub-Delivery")
    signature = request.headers.get(SIGNATURE_HEADER)

    if not event or not delivery_id:
        raise HTTPException(
            status_code=400,
            detail="Missing X-GitHub-Event or X-GitHub-Delivery header",
        )

    try:
        verify_signature(raw_body, signature)
    except WebhookVerificationError as exc:
        # Logged at warning rather than error: a mismatch is far more often a
        # stale secret after a rotation than a genuine forgery attempt.
        logger.warning("[github-webhook] rejected delivery %s (%s): %s", delivery_id, event, exc)
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc

    try:
        payload = json.loads(raw_body)
    except json.JSONDecodeError as exc:
        raise HTTPException(status_code=400, detail="Body is not valid JSON") from exc

    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="Webhook payload must be a JSON object")

    background_tasks.add_task(_process_delivery, delivery_id, event, payload)

    return WebhookAck(accepted=True, event=event, delivery_id=delivery_id)


def _process_delivery(delivery_id: str, event: str, payload: dict) -> None:
    """Record and dispatch a delivery on its own DB session.

    Runs after the response is sent. Sync (not async) so FastAPI runs it in
    the threadpool, where blocking SQLAlchemy calls are fine.
    """
    db = SessionLocal()
    try:
        row = record_delivery(db, delivery_id=delivery_id, event=event, payload=payload)
        if row is None:
            return  # duplicate delivery; already handled
        dispatch(db, row)
    except Exception:
        # A failure here is already recorded on the row by dispatch(); this
        # guard covers record_delivery itself blowing up, where there is no
        # row to annotate. Never let it escape into the threadpool.
        logger.exception("[github-webhook] could not process delivery %s", delivery_id)
    finally:
        db.close()
