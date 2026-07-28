"""QuickBooks Time (formerly TSheets) API client.

This is the *second* destination the Workforce sync can write hours to.
QBO TimeActivity (see `workforce_qb_client.py`) lands hours on the
accounting side only; QuickBooks Time is the system behind the employee
Workforce portal's time view, so hours written here are visible to the
employee before payroll — and QB Time exports approved timesheets into
QBO on its own, which is exactly why the sync must target one system or
the other, never both.

Public surfaces (mirroring the QBO client's layout):

- **Verification:** `verify_token` — live GET /current_user, used by the
  admin endpoint to validate a pasted token before storing it.
- **Discovery:** `fetch_qbtime_users` (email → user id) and
  `fetch_qbtime_jobcodes` (name → jobcode id). Jobcodes are QB Time's
  "what you worked on"; with the QB Time ↔ QBO link active, QBO
  customers appear here as regular jobcodes, so the name-match plays the
  same role as the QBO customer map.
- **Write:** `create_timesheets` — batched POST /timesheets of *manual*
  timesheets (date + duration in seconds). The API reports success
  per-timesheet inside an HTTP 200, so results come back aligned with
  the input order instead of as one pass/fail.

Auth model: unlike QBO's OAuth dance, QB Time uses a static bearer token
the QB admin mints in the QB Time UI (Feature Add-ons → API → Add a new
application). The token carries that admin's permissions; storage is
encrypted via `workforce_crypto` and the plaintext never leaves the
backend.

Rate limits: 300 requests per 5 minutes per token; 429 on excess. Same
posture as the QBO client — surface a typed rate-limit error so the sync
worker stops the run gracefully instead of spinning.

API reference: https://tsheetsteam.github.io/api_docs/
"""

import contextlib
import contextvars
import logging
import os
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date
from typing import Any

import httpx

logger = logging.getLogger(__name__)

REQUEST_TIMEOUT_SECONDS = 30.0

# GET /users and /jobcodes page at most 200 results per request.
PAGE_LIMIT = 200

# POST /timesheets rejects batches over 50 with an HTTP 413.
MAX_TIMESHEETS_PER_BATCH = 50

# Run-scoped connection pool, same pattern as workforce_qb_client: a sync
# run makes many calls serially, and without pooling each one pays a new
# TCP+TLS handshake. Tests inject an httpx.Client built on a MockTransport
# through the same seam.
_run_client: contextvars.ContextVar[httpx.Client | None] = contextvars.ContextVar(
    "_qbtime_run_client", default=None
)


@contextlib.contextmanager
def connection_pool(client: httpx.Client | None = None) -> Iterator[None]:
    """Bind one keep-alive httpx.Client for a batch of QB Time calls.

    Bounded to the `with` block; the client is closed on exit, including
    on exception. `client` exists for tests (MockTransport injection).
    """
    own = client or httpx.Client(timeout=REQUEST_TIMEOUT_SECONDS)
    token = _run_client.set(own)
    try:
        yield
    finally:
        _run_client.reset(token)
        own.close()


def _api_base_url() -> str:
    """Resolve the QB Time API base URL — env override or production default.

    There is no Intuit-provided sandbox for QB Time; the override exists
    so tests and local mocks can point the client at a fake server.
    Treats empty strings as unset (docker-compose `KEY=${KEY}` rows).
    """
    raw = os.getenv("QBTIME_API_BASE_URL")
    base = raw if raw else "https://rest.tsheets.com/api/v1"
    return base.rstrip("/")


# ── Errors ───────────────────────────────────────────────────────────────


class QBTimeApiError(RuntimeError):
    """Non-2xx response from the QB Time API. Status code attached so
    callers can decide whether to surface, retry, or skip."""

    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class QBTimeAuthError(QBTimeApiError):
    """401/403 — the token is invalid, revoked, or lacks permissions.
    Callers should treat this as "the admin must mint/paste a new token",
    not as a transient failure."""


class QBTimeRateLimitError(QBTimeApiError):
    """429 — over the 300-calls-per-5-minutes window. The sync worker
    should stop the current run and let the next trigger sweep the rest."""


# ── Requests ─────────────────────────────────────────────────────────────


def _request(
    method: str,
    path: str,
    token: str,
    params: dict[str, Any] | None = None,
    json_body: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """One QB Time API call, mapping error statuses to typed errors.

    Network-level failures (DNS, timeout, TLS) surface as QBTimeApiError
    with no status code — callers can't act differently on them, and the
    admin-facing message ("couldn't reach QuickBooks Time") is the same.
    """
    url = f"{_api_base_url()}{path}"
    headers = {"Authorization": f"Bearer {token}"}
    try:
        pooled = _run_client.get()
        if pooled is not None:
            resp = pooled.request(method, url, params=params, json=json_body, headers=headers)
        else:
            resp = httpx.request(
                method,
                url,
                params=params,
                json=json_body,
                headers=headers,
                timeout=REQUEST_TIMEOUT_SECONDS,
            )
    except httpx.HTTPError as e:
        raise QBTimeApiError(f"QuickBooks Time request failed: {e}") from e

    if resp.status_code in (401, 403):
        raise QBTimeAuthError(
            "QuickBooks Time rejected the token (invalid, revoked, or missing permissions).",
            status_code=resp.status_code,
        )
    if resp.status_code == 429:
        raise QBTimeRateLimitError(
            "QuickBooks Time rate limit hit (300 calls / 5 min).",
            status_code=429,
        )
    if resp.status_code >= 300:
        raise QBTimeApiError(
            f"QuickBooks Time API error {resp.status_code}: {resp.text[:300]}",
            status_code=resp.status_code,
        )
    try:
        return resp.json()
    except ValueError as e:
        raise QBTimeApiError("QuickBooks Time returned a non-JSON response.") from e


def _paginate(path: str, token: str, params: dict[str, Any], result_key: str) -> Iterator[dict]:
    """Yield objects from `results.<result_key>` across all pages.

    QB Time list responses are `{"results": {<key>: {"<id>": {...}}},
    "more": bool}` — a map keyed by object id, plus a `more` flag that
    signals another page exists.
    """
    page = 1
    while True:
        payload = _request("GET", path, token, params={**params, "limit": PAGE_LIMIT, "page": page})
        objects = (payload.get("results") or {}).get(result_key) or {}
        yield from objects.values()
        if not payload.get("more"):
            return
        page += 1


# ── Verification ─────────────────────────────────────────────────────────


def verify_token(token: str) -> str:
    """Validate a QB Time token with a live GET /current_user call.

    Returns a human-readable label for the identity the token acts as —
    "First Last (email)" — which the Integrations card displays so the
    admin can confirm the token belongs to the right QB Time admin.

    Raises QBTimeAuthError for a bad token, QBTimeApiError for anything
    else (network, outage, unexpected payload).
    """
    payload = _request("GET", "/current_user", token)

    # Response shape: {"results": {"users": {"<id>": {...}}}} — a map with
    # exactly one entry for the token's owner.
    users = (payload.get("results") or {}).get("users") or {}
    user = next(iter(users.values()), None)
    if not isinstance(user, dict):
        raise QBTimeApiError("QuickBooks Time /current_user response had no user payload.")

    first = (user.get("first_name") or "").strip()
    last = (user.get("last_name") or "").strip()
    email = (user.get("email") or "").strip()
    name = " ".join(part for part in (first, last) if part)
    if name and email:
        return f"{name} ({email})"
    return name or email or "QuickBooks Time user"


# ── Discovery ────────────────────────────────────────────────────────────


def fetch_qbtime_users(token: str) -> dict[str, int]:
    """Map of lowercased email → QB Time user id, for active users.

    Plays the same role as the QBO email → employee map: Arsenal matches
    people by email, so a QB Time user without an email can never receive
    synced hours and is skipped (logged, not fatal — the sync reports the
    unmatched developer, which is the actionable side of the gap).
    """
    mapping: dict[str, int] = {}
    for user in _paginate("/users", token, {"active": "yes"}, "users"):
        email = (user.get("email") or "").lower().strip()
        user_id = user.get("id")
        if not email or not isinstance(user_id, int):
            logger.info("QB Time user %s has no usable email; skipping.", user.get("id"))
            continue
        mapping[email] = user_id
    return mapping


def fetch_qbtime_jobcodes(token: str) -> dict[str, int]:
    """Map of lowercased jobcode name → jobcode id, for active regular jobcodes.

    'regular' (the API default, pinned here explicitly) is the type QBO
    customers import as via the QB Time ↔ QBO link — PTO and break
    jobcodes are never valid targets for synced client hours.
    """
    mapping: dict[str, int] = {}
    for jobcode in _paginate("/jobcodes", token, {"active": "yes", "type": "regular"}, "jobcodes"):
        name = (jobcode.get("name") or "").lower().strip()
        jobcode_id = jobcode.get("id")
        if not name or not isinstance(jobcode_id, int):
            continue
        mapping[name] = jobcode_id
    return mapping


# ── Write ────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class ManualTimesheet:
    """One manual timesheet to create. `duration_seconds` because that's
    the API's unit — callers converting from Arsenal hours multiply by
    3600 at the call site, where the unit change is visible."""

    user_id: int
    jobcode_id: int
    txn_date: date
    duration_seconds: int
    notes: str = ""


@dataclass(frozen=True)
class TimesheetResult:
    """Per-timesheet outcome of a batch create, aligned with input order."""

    ok: bool
    timesheet_id: int | None
    status_code: int | None
    message: str


def create_timesheets(token: str, sheets: list[ManualTimesheet]) -> list[TimesheetResult]:
    """Create manual timesheets in one batch POST (max 50 per call).

    The API responds 200 at the HTTP level and reports success or failure
    PER TIMESHEET via `_status_code` on each result object (200/201 =
    created; 403/406/417 = that sheet failed), keyed by the 1-based
    position of the submitted item. Callers must check each result — a
    200 response does not mean every sheet landed.

    Batch-level failures (bad token, 429, network) raise the usual typed
    errors instead of returning results.
    """
    if not sheets:
        return []
    if len(sheets) > MAX_TIMESHEETS_PER_BATCH:
        # The API would answer HTTP 413; failing loudly here keeps the
        # chunking bug at the caller instead of surfacing as an opaque
        # upstream error mid-sync.
        raise ValueError(
            f"QB Time accepts at most {MAX_TIMESHEETS_PER_BATCH} timesheets per request, "
            f"got {len(sheets)}. Chunk the batch at the call site."
        )

    payload = _request(
        "POST",
        "/timesheets",
        token,
        json_body={
            "data": [
                {
                    "user_id": sheet.user_id,
                    "jobcode_id": sheet.jobcode_id,
                    "type": "manual",
                    "date": sheet.txn_date.isoformat(),
                    "duration": int(sheet.duration_seconds),
                    "notes": sheet.notes,
                }
                for sheet in sheets
            ]
        },
    )

    returned = (payload.get("results") or {}).get("timesheets") or {}
    results: list[TimesheetResult] = []
    for position in range(1, len(sheets) + 1):
        item = returned.get(str(position))
        if not isinstance(item, dict):
            results.append(
                TimesheetResult(
                    ok=False,
                    timesheet_id=None,
                    status_code=None,
                    message=f"No result returned for submitted timesheet #{position}.",
                )
            )
            continue
        status_code = item.get("_status_code")
        created = status_code in (200, 201)
        message = str(item.get("_status_message") or "")
        # `_status_extra` carries the actionable detail on failures
        # (e.g. which property was rejected, or the conflicting sheet).
        extra = item.get("_status_extra")
        if extra:
            message = f"{message}: {extra}" if message else str(extra)
        timesheet_id = item.get("id") if created else None
        results.append(
            TimesheetResult(
                ok=created,
                timesheet_id=timesheet_id if isinstance(timesheet_id, int) else None,
                status_code=status_code if isinstance(status_code, int) else None,
                message=message,
            )
        )
    return results
