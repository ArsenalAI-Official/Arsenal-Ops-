"""Tests for the GitHub webhook receiver — signature auth, dedupe, dispatch.

The signature layer is where a mistake is most expensive: a webhook endpoint
that accepts unverified payloads is an unauthenticated write path into the
work-item table. So the verification tests are deliberately adversarial —
wrong secret, absent header, wrong prefix, tampered body, and the
fail-closed-when-unconfigured case all get their own test.

Run with:
    cd backend && python -m pytest tests/test_github_webhook.py -v
"""

from __future__ import annotations

import hashlib
import hmac
import json

import pytest

from models.github_installation import GitHubInstallation
from models.github_webhook_event import (
    STATUS_FAILED,
    STATUS_IGNORED,
    STATUS_PROCESSED,
    GitHubWebhookEvent,
)
from services.github_webhook import (
    SIGNATURE_HEADER,
    WebhookVerificationError,
    dispatch,
    expected_signature,
    is_configured,
    record_delivery,
    verify_signature,
)

SECRET = "test-webhook-secret"


def _recorded(db, **kwargs) -> GitHubWebhookEvent:
    """`record_delivery` with the duplicate-delivery None narrowed away.

    Every test below except the dedupe one expects a fresh delivery, so the
    Optional return is noise at the call site — and passing it straight into
    `dispatch` would not typecheck.
    """
    row = record_delivery(db, **kwargs)
    assert row is not None, "expected a fresh delivery, got a duplicate"
    return row


def sign(body: bytes, secret: str = SECRET) -> str:
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def _installation_payload(
    action: str = "created",
    installation_id: int = 555,
    *,
    login: str = "ArsenalAI-Official",
    suspended_at: str | None = None,
    repository_selection: str = "selected",
) -> dict:
    return {
        "action": action,
        "installation": {
            "id": installation_id,
            "account": {"id": 99, "login": login, "type": "Organization"},
            "repository_selection": repository_selection,
            "suspended_at": suspended_at,
        },
    }


# ------------------------------------------------------------ signature verification


def test_valid_signature_passes():
    body = b'{"action":"opened"}'
    verify_signature(body, sign(body), secret=SECRET)  # must not raise


def test_expected_signature_matches_a_known_hmac():
    body = b'{"zen":"keep it logically awesome"}'
    manual = "sha256=" + hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest()
    assert expected_signature(body, SECRET) == manual


def test_wrong_secret_is_rejected():
    body = b'{"action":"opened"}'
    with pytest.raises(WebhookVerificationError, match="mismatch"):
        verify_signature(body, sign(body, "the-wrong-secret"), secret=SECRET)


def test_tampered_body_is_rejected():
    """A signature valid for one body must not validate a different body."""
    signature = sign(b'{"action":"opened"}')
    with pytest.raises(WebhookVerificationError, match="mismatch"):
        verify_signature(b'{"action":"closed"}', signature, secret=SECRET)


def test_missing_signature_header_is_rejected():
    with pytest.raises(WebhookVerificationError, match="Missing"):
        verify_signature(b"{}", None, secret=SECRET)


def test_signature_without_the_sha256_prefix_is_rejected():
    """A bare hex digest (or an sha1= header) must not be accepted."""
    bare = hmac.new(SECRET.encode(), b"{}", hashlib.sha256).hexdigest()
    with pytest.raises(WebhookVerificationError, match="must start with"):
        verify_signature(b"{}", bare, secret=SECRET)


def test_unconfigured_secret_fails_closed_with_503():
    """No secret must mean refusal, never acceptance of an unverified body."""
    body = b"{}"
    with pytest.raises(WebhookVerificationError) as exc:
        verify_signature(body, sign(body), secret="")
    assert exc.value.status_code == 503


def test_caller_auth_failure_is_401_not_503():
    """A bad signature is the caller's fault; the status must distinguish it."""
    with pytest.raises(WebhookVerificationError) as exc:
        verify_signature(b"{}", "sha256=deadbeef", secret=SECRET)
    assert exc.value.status_code == 401


def test_is_configured_reflects_the_environment(monkeypatch):
    monkeypatch.delenv("GITHUB_WEBHOOK_SECRET", raising=False)
    assert not is_configured()
    monkeypatch.setenv("GITHUB_WEBHOOK_SECRET", SECRET)
    assert is_configured()


def test_blank_secret_counts_as_unconfigured(monkeypatch):
    """A whitespace-only value in .env must not enable verification."""
    monkeypatch.setenv("GITHUB_WEBHOOK_SECRET", "   ")
    assert not is_configured()


# ------------------------------------------------------------------ delivery dedupe


def test_record_delivery_persists_metadata(db):
    payload = _installation_payload()
    row = _recorded(db, delivery_id="d-1", event="installation", payload=payload)

    assert row is not None
    assert row.event == "installation"
    assert row.action == "created"
    assert row.installation_id == 555
    assert row.payload == payload


def test_duplicate_delivery_returns_none(db):
    """Uses record_delivery directly — the None return IS what's under test."""
    payload = {"action": "opened"}
    assert record_delivery(db, delivery_id="d-dup", event="pull_request", payload=payload)
    assert record_delivery(db, delivery_id="d-dup", event="pull_request", payload=payload) is None
    assert db.query(GitHubWebhookEvent).filter_by(delivery_id="d-dup").count() == 1


def test_delivery_without_installation_records_null_id(db):
    """App-level events (e.g. ping) arrive before any installation exists."""
    row = _recorded(db, delivery_id="d-ping", event="ping", payload={"zen": "hi"})
    assert row is not None
    assert row.installation_id is None
    assert row.action is None


# ----------------------------------------------------------------------- dispatch


def test_installation_created_upserts_the_mirror_row(db):
    row = _recorded(db, delivery_id="d-2", event="installation", payload=_installation_payload())
    dispatch(db, row)

    install = db.query(GitHubInstallation).filter_by(installation_id=555).one()
    assert install.account_login == "ArsenalAI-Official"
    assert install.account_type == "Organization"
    assert install.is_active
    assert row.status == STATUS_PROCESSED
    assert row.processed_at is not None


def test_installation_event_is_idempotent_across_replays(db):
    """Two deliveries for the same installation must not duplicate the row."""
    for delivery_id in ("d-a", "d-b"):
        row = _recorded(
            db,
            delivery_id=delivery_id,
            event="installation",
            payload=_installation_payload(login="ArsenalAI-Official"),
        )
        dispatch(db, row)

    assert db.query(GitHubInstallation).filter_by(installation_id=555).count() == 1


def test_suspend_marks_the_installation_inactive(db):
    created = _recorded(
        db, delivery_id="d-3", event="installation", payload=_installation_payload()
    )
    dispatch(db, created)

    suspended = _recorded(
        db,
        delivery_id="d-4",
        event="installation",
        payload=_installation_payload(action="suspend", suspended_at="2026-07-27T12:00:00Z"),
    )
    dispatch(db, suspended)

    install = db.query(GitHubInstallation).filter_by(installation_id=555).one()
    assert install.suspended_at is not None
    assert install.suspended_at.tzinfo is None, "must be naive UTC for column comparisons"
    assert not install.is_active


def test_unsuspend_clears_the_suspension(db):
    for delivery_id, payload in (
        ("d-5", _installation_payload(action="suspend", suspended_at="2026-07-27T12:00:00Z")),
        ("d-6", _installation_payload(action="unsuspend")),
    ):
        dispatch(db, _recorded(db, delivery_id=delivery_id, event="installation", payload=payload))

    install = db.query(GitHubInstallation).filter_by(installation_id=555).one()
    assert install.suspended_at is None
    assert install.is_active


def test_deleted_removes_the_installation(db):
    dispatch(
        db,
        _recorded(db, delivery_id="d-7", event="installation", payload=_installation_payload()),
    )
    assert db.query(GitHubInstallation).filter_by(installation_id=555).count() == 1

    dispatch(
        db,
        _recorded(
            db,
            delivery_id="d-8",
            event="installation",
            payload=_installation_payload(action="deleted"),
        ),
    )
    assert db.query(GitHubInstallation).filter_by(installation_id=555).count() == 0


def test_repository_selection_is_tracked(db):
    dispatch(
        db,
        _recorded(
            db,
            delivery_id="d-9",
            event="installation",
            payload=_installation_payload(repository_selection="all"),
        ),
    )
    assert (
        db.query(GitHubInstallation).filter_by(installation_id=555).one().repository_selection
        == "all"
    )


def test_ping_is_processed(db):
    row = _recorded(db, delivery_id="d-ping2", event="ping", payload={"zen": "hi"})
    dispatch(db, row)
    assert row.status == STATUS_PROCESSED


def test_unhandled_event_is_recorded_as_ignored(db):
    """An unsubscribed event must be recorded, not silently lost."""
    row = _recorded(db, delivery_id="d-10", event="issues", payload={"action": "opened"})
    dispatch(db, row)
    assert row.status == STATUS_IGNORED
    assert row.processed_at is not None


def test_pull_request_event_is_dispatched_to_the_link_handler(db):
    """PR 3 wired `pull_request` in; it must no longer land as IGNORED."""
    row = _recorded(
        db,
        delivery_id="d-10-pr",
        event="pull_request",
        payload={
            "action": "opened",
            "repository": {"full_name": "org/repo"},
            "pull_request": {
                "id": 1,
                "number": 5,
                "title": "No ticket key here",
                "state": "open",
                "user": {"login": "octodev"},
                "head": {"ref": "chore/cleanup"},
                "base": {"ref": "main"},
            },
        },
    )
    dispatch(db, row)
    assert row.status == STATUS_PROCESSED


def test_a_malformed_pull_request_payload_is_recorded_as_skipped(db):
    """A handler that skips must NOT be recorded as processed.

    Marking a skip `processed` made "applied" and "dropped" indistinguishable
    in the table — the exact distinction a retry sweep, or someone debugging a
    PR link that never appeared, needs to be able to make.
    """
    row = _recorded(db, delivery_id="d-10-bad", event="pull_request", payload={"action": "opened"})
    dispatch(db, row)
    assert row.status == STATUS_IGNORED
    assert row.error is not None
    assert "malformed_payload" in row.error
    assert row.processed_at is not None


def test_installation_event_missing_an_id_does_not_crash(db):
    """A malformed payload must be recorded, not raise into the threadpool."""
    row = _recorded(db, delivery_id="d-11", event="installation", payload={"action": "created"})
    dispatch(db, row)
    assert row.status == STATUS_PROCESSED
    assert db.query(GitHubInstallation).count() == 0


# ------------------------------------------------------------------ HTTP surface


def _post(
    test_client,
    body: dict,
    *,
    signature: str | None = None,
    event: str = "ping",
    delivery: str | None = "http-1",
    headers: dict | None = None,
):
    raw = json.dumps(body).encode()
    hdrs = {"X-GitHub-Event": event}
    if delivery:
        hdrs["X-GitHub-Delivery"] = delivery
    if signature is None:
        signature = sign(raw)
    if signature:
        hdrs[SIGNATURE_HEADER] = signature
    hdrs.update(headers or {})
    return test_client.post("/api/webhooks/github", content=raw, headers=hdrs)


def test_endpoint_accepts_a_correctly_signed_delivery(test_client, monkeypatch):
    monkeypatch.setenv("GITHUB_WEBHOOK_SECRET", SECRET)
    response = _post(test_client, {"zen": "hi"})
    assert response.status_code == 202
    assert response.json() == {"accepted": True, "event": "ping", "delivery_id": "http-1"}


def test_endpoint_rejects_a_bad_signature_with_401(test_client, monkeypatch):
    monkeypatch.setenv("GITHUB_WEBHOOK_SECRET", SECRET)
    response = _post(test_client, {"zen": "hi"}, signature="sha256=deadbeef")
    assert response.status_code == 401


def test_endpoint_rejects_when_no_secret_configured(test_client, monkeypatch):
    monkeypatch.delenv("GITHUB_WEBHOOK_SECRET", raising=False)
    response = _post(test_client, {"zen": "hi"})
    assert response.status_code == 503


def test_endpoint_requires_the_github_headers(test_client, monkeypatch):
    monkeypatch.setenv("GITHUB_WEBHOOK_SECRET", SECRET)
    response = _post(test_client, {"zen": "hi"}, delivery=None)
    assert response.status_code == 400


def test_endpoint_rejects_a_non_json_body(test_client, monkeypatch):
    """Signature is verified first, so this must be a signed-but-invalid body."""
    monkeypatch.setenv("GITHUB_WEBHOOK_SECRET", SECRET)
    raw = b"not json at all"
    response = test_client.post(
        "/api/webhooks/github",
        content=raw,
        headers={
            "X-GitHub-Event": "ping",
            "X-GitHub-Delivery": "http-2",
            SIGNATURE_HEADER: sign(raw),
        },
    )
    assert response.status_code == 400


def test_endpoint_rejects_a_json_array_body(test_client, monkeypatch):
    monkeypatch.setenv("GITHUB_WEBHOOK_SECRET", SECRET)
    raw = b"[1,2,3]"
    response = test_client.post(
        "/api/webhooks/github",
        content=raw,
        headers={
            "X-GitHub-Event": "ping",
            "X-GitHub-Delivery": "http-3",
            SIGNATURE_HEADER: sign(raw),
        },
    )
    assert response.status_code == 400


def test_endpoint_needs_no_arsenal_authentication(test_client, monkeypatch):
    """GitHub has no Arsenal session — the signature is the only credential."""
    monkeypatch.setenv("GITHUB_WEBHOOK_SECRET", SECRET)
    response = _post(test_client, {"zen": "hi"}, delivery="http-4")
    assert response.status_code == 202, "must not require an Authorization header"


# ------------------------------------------------------- end-to-end (request -> DB)
#
# The background task deliberately opens its own session via SessionLocal(),
# because the request-scoped session is closed once the response is sent. That
# bypasses the `test_client` dependency override, so these tests patch the
# factory in the router's namespace to hand back the test session — otherwise
# the HTTP tests above only ever prove the request path, never the persistence.


@pytest.fixture
def wired_client(test_client, db, monkeypatch):
    """test_client whose background task writes to the test session."""

    class _NoCloseSession:
        """Proxy that ignores close() so the fixture session outlives the task."""

        def __init__(self, session):
            self._session = session

        def __getattr__(self, name):
            return getattr(self._session, name)

        def close(self):
            pass

    monkeypatch.setattr("routers.github_webhook.SessionLocal", lambda: _NoCloseSession(db))
    monkeypatch.setenv("GITHUB_WEBHOOK_SECRET", SECRET)
    return test_client


def test_signed_delivery_is_persisted_end_to_end(wired_client, db):
    response = _post(wired_client, {"zen": "hi"}, event="ping", delivery="e2e-1")
    assert response.status_code == 202

    row = db.query(GitHubWebhookEvent).filter_by(delivery_id="e2e-1").one()
    assert row.event == "ping"
    assert row.status == STATUS_PROCESSED


def test_installation_delivery_creates_the_mirror_end_to_end(wired_client, db):
    response = _post(
        wired_client,
        _installation_payload(installation_id=777, login="ArsenalAI-Official"),
        event="installation",
        delivery="e2e-2",
    )
    assert response.status_code == 202

    install = db.query(GitHubInstallation).filter_by(installation_id=777).one()
    assert install.account_login == "ArsenalAI-Official"
    assert db.query(GitHubWebhookEvent).filter_by(delivery_id="e2e-2").one().status == (
        STATUS_PROCESSED
    )


def test_replayed_delivery_is_stored_once_end_to_end(wired_client, db):
    """GitHub retries deliveries; the second must not double-apply."""
    payload = _installation_payload(installation_id=888)
    for _ in range(2):
        assert (
            _post(wired_client, payload, event="installation", delivery="e2e-3").status_code == 202
        )

    assert db.query(GitHubWebhookEvent).filter_by(delivery_id="e2e-3").count() == 1
    assert db.query(GitHubInstallation).filter_by(installation_id=888).count() == 1


def test_rejected_delivery_writes_nothing(wired_client, db):
    """A forged delivery must not leave a row behind."""
    before = db.query(GitHubWebhookEvent).count()
    response = _post(wired_client, {"zen": "hi"}, signature="sha256=deadbeef", delivery="e2e-4")
    assert response.status_code == 401
    assert db.query(GitHubWebhookEvent).count() == before


# --------------------------------------------- error-path ordering (regression)


def test_a_failing_handler_marks_the_delivery_failed(db, monkeypatch):
    """The error path must record FAILED, not strand the row at `received`.

    Regression for a live-testing find: `dispatch` logged `row.delivery_id`
    BEFORE `db.rollback()`. After a failed flush the Session needs a rollback,
    so that attribute access raised PendingRollbackError, `_finish` never ran,
    and the row kept its initial `received` status — hiding the real error.
    """
    row = _recorded(
        db,
        delivery_id="d-fail",
        event="pull_request",
        payload={
            "action": "opened",
            "repository": {"full_name": "o/r"},
            "pull_request": {"number": 1},
        },
    )

    def boom(*_args, **_kwargs):
        raise RuntimeError("handler exploded")

    monkeypatch.setattr("services.github_link.handle_pull_request_event", boom)

    dispatch(db, row)  # must not raise

    assert row.status == STATUS_FAILED
    assert row.error is not None
    assert "handler exploded" in row.error
    assert row.processed_at is not None


def test_a_real_flush_failure_still_records_the_delivery_as_failed(db, monkeypatch):
    """The exact shape that broke in production, reproduced faithfully.

    A mock that merely *raises* IntegrityError is not enough — it leaves the
    Session healthy, so the buggy ordering passes. The bug needed a genuine
    failed flush, which puts the Session into the pending-rollback state where
    any subsequent attribute read raises instead of returning a value.

    So this handler performs a real duplicate INSERT and lets the flush fail.
    """
    row = _recorded(db, delivery_id="d-flush", event="push", payload={"ref": "refs/heads/main"})

    def duplicate_insert(session, _payload):
        # Violates github_webhook_events.delivery_id UNIQUE on flush.
        session.add(
            GitHubWebhookEvent(delivery_id="d-flush", event="push", payload={}),
        )
        session.flush()

    monkeypatch.setattr("services.github_activity.handle_push_event", duplicate_insert)

    dispatch(db, row)  # must not raise

    assert row.status == STATUS_FAILED, "must not be left stranded at `received`"
    assert row.error is not None
    assert row.processed_at is not None
