"""QB Time token endpoints — PUT/DELETE /api/admin/workforce/qbtime/token.

Covers the Phase-1 (credentials) guarantees:
- the token is verified live before anything persists,
- it's stored encrypted and NEVER appears in any API response,
- QBO must be connected first (the token attaches to the singleton row),
- removal is idempotent,
- the endpoints are capability-gated.

`verify_token` is monkeypatched at the router import site — these tests
exercise the endpoint contract, not the HTTP client (which is unit-
testable separately and, for /current_user, has no sandbox anyway).
"""

import pytest
from cryptography.fernet import Fernet

from models.workforce_integration import WorkforceIntegration
from services import workforce_crypto
from services.workforce_qbtime_client import QBTimeApiError, QBTimeAuthError

TOKEN_URL = "/api/admin/workforce/qbtime/token"
STATUS_URL = "/api/admin/workforce/status"

PLAINTEXT = "S.1234567890abcdef"
LABEL = "Sahil Fayaz (sahil.fayaz@arsenalai.com)"


@pytest.fixture(autouse=True)
def crypto_key(monkeypatch):
    """Every test gets a working Fernet key — the endpoints preflight it."""
    monkeypatch.setenv("WORKFORCE_TOKEN_ENCRYPTION_KEY", Fernet.generate_key().decode())


@pytest.fixture
def verify_ok(monkeypatch):
    """Stub the live QB Time verification to succeed with a known label."""
    monkeypatch.setattr("routers.workforce.verify_token", lambda token: LABEL)


def seed_integration(db) -> WorkforceIntegration:
    """Minimal connected-QBO row for the token to attach to."""
    row = WorkforceIntegration(
        realm_id="1234567890",
        refresh_token_ciphertext=workforce_crypto.encrypt("refresh-token"),
    )
    db.add(row)
    db.commit()
    return row


def auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def test_put_requires_qbo_connection_first(test_client, admin_user, verify_ok):
    _, token = admin_user
    resp = test_client.put(TOKEN_URL, json={"token": PLAINTEXT}, headers=auth(token))
    assert resp.status_code == 409
    assert "Connect QuickBooks Online first" in resp.json()["detail"]


def test_put_rejects_empty_token(test_client, db, admin_user, verify_ok):
    _, token = admin_user
    seed_integration(db)
    resp = test_client.put(TOKEN_URL, json={"token": "   "}, headers=auth(token))
    assert resp.status_code == 400


def test_put_stores_encrypted_token_and_label(test_client, db, admin_user, verify_ok):
    user, token = admin_user
    row = seed_integration(db)

    resp = test_client.put(TOKEN_URL, json={"token": PLAINTEXT}, headers=auth(token))
    assert resp.status_code == 200
    assert resp.json() == {"configured": True, "account_label": LABEL}

    db.refresh(row)
    assert row.qbtime_token_ciphertext is not None
    # Encrypted at rest, decryptable round-trip.
    assert row.qbtime_token_ciphertext != PLAINTEXT
    assert workforce_crypto.decrypt(row.qbtime_token_ciphertext) == PLAINTEXT
    assert row.qbtime_account_label == LABEL
    assert row.qbtime_connected_by_user_id == user.id
    assert row.qbtime_connected_at is not None


def test_put_bad_token_is_400_and_nothing_stored(test_client, db, admin_user, monkeypatch):
    _, token = admin_user
    row = seed_integration(db)

    def raise_auth(_token):
        raise QBTimeAuthError("rejected", status_code=401)

    monkeypatch.setattr("routers.workforce.verify_token", raise_auth)
    resp = test_client.put(TOKEN_URL, json={"token": PLAINTEXT}, headers=auth(token))
    assert resp.status_code == 400
    db.refresh(row)
    assert row.qbtime_token_ciphertext is None


def test_put_upstream_failure_is_502_and_nothing_stored(test_client, db, admin_user, monkeypatch):
    _, token = admin_user
    row = seed_integration(db)

    def raise_api(_token):
        raise QBTimeApiError("QuickBooks Time request failed: timeout")

    monkeypatch.setattr("routers.workforce.verify_token", raise_api)
    resp = test_client.put(TOKEN_URL, json={"token": PLAINTEXT}, headers=auth(token))
    assert resp.status_code == 502
    db.refresh(row)
    assert row.qbtime_token_ciphertext is None


def test_status_reports_configured_but_never_the_token(test_client, db, admin_user, verify_ok):
    _, token = admin_user
    seed_integration(db)
    test_client.put(TOKEN_URL, json={"token": PLAINTEXT}, headers=auth(token))

    resp = test_client.get(STATUS_URL, headers=auth(token))
    assert resp.status_code == 200
    integration = resp.json()["integration"]
    assert integration["qbtime_configured"] is True
    assert integration["qbtime_account_label"] == LABEL
    assert "qbtime_token_ciphertext" not in integration
    # Neither the plaintext nor the ciphertext leaks anywhere in the body.
    row = db.query(WorkforceIntegration).first()
    assert PLAINTEXT not in resp.text
    assert row.qbtime_token_ciphertext not in resp.text


def test_delete_clears_and_is_idempotent(test_client, db, admin_user, verify_ok):
    _, token = admin_user
    row = seed_integration(db)
    test_client.put(TOKEN_URL, json={"token": PLAINTEXT}, headers=auth(token))

    resp = test_client.delete(TOKEN_URL, headers=auth(token))
    assert resp.status_code == 200
    assert resp.json() == {"configured": False, "account_label": None}
    db.refresh(row)
    assert row.qbtime_token_ciphertext is None
    assert row.qbtime_account_label is None
    assert row.qbtime_connected_at is None
    assert row.qbtime_connected_by_user_id is None

    # Second delete (and delete with no row at all) stays 200.
    assert test_client.delete(TOKEN_URL, headers=auth(token)).status_code == 200


def test_requires_admin_capability(test_client, db, dev_user, verify_ok):
    _, token = dev_user
    seed_integration(db)
    assert (
        test_client.put(TOKEN_URL, json={"token": PLAINTEXT}, headers=auth(token)).status_code
        == 403
    )
    assert test_client.delete(TOKEN_URL, headers=auth(token)).status_code == 403
