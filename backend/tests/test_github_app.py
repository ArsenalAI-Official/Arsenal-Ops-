"""Tests for GitHub App authentication — App JWTs and installation tokens.

No network and no real GitHub App. An RSA keypair is generated per test
session so the RS256 signing path is exercised for real (a mocked signer
would hide exactly the PEM-handling bugs this module exists to prevent),
while ``httpx.post`` is monkeypatched to stand in for GitHub.

Covers:
  1. Configuration gating — is_configured / the named-missing-vars error.
  2. App JWT claims — iss, backdated iat, and the 10-minute exp ceiling.
  3. PEM normalization — literal ``\\n`` escapes from .env-style secrets.
  4. Installation-token caching, early refresh, and force_refresh.
  5. GitHub error-status mapping (401/403/404/other).
  6. GitHubService credential precedence + per-request header rebuild.

Run with:
    cd backend && python -m pytest tests/test_github_app.py -v
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from jose import jwt

from services.github_app import (
    GitHubAppAuth,
    GitHubAppError,
    InstallationToken,
    _normalize_private_key,
    _parse_expiry,
)
from services.github_service import GitHubService
from time_utils import utcnow

APP_ID = "123456"


@pytest.fixture(scope="module")
def keypair() -> tuple[str, str]:
    """Return (private_pem, public_pem) for signing and verifying test JWTs."""
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    private_pem = key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode()
    public_pem = (
        key.public_key()
        .public_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        .decode()
    )
    return private_pem, public_pem


@pytest.fixture
def auth(keypair) -> GitHubAppAuth:
    private_pem, _ = keypair
    return GitHubAppAuth(app_id=APP_ID, private_key=private_pem)


class _FakeResponse:
    def __init__(self, status_code: int, payload: dict | None = None, text: str = ""):
        self.status_code = status_code
        self._payload = payload or {}
        self.text = text or str(payload)

    def json(self) -> dict:
        return self._payload


# ---------------------------------------------------------------- configuration


def test_is_configured_requires_both_id_and_key(keypair):
    private_pem, _ = keypair
    assert GitHubAppAuth(app_id=APP_ID, private_key=private_pem).is_configured()
    assert not GitHubAppAuth(app_id=APP_ID, private_key="").is_configured()
    assert not GitHubAppAuth(app_id="", private_key=private_pem).is_configured()


def test_unconfigured_error_names_the_missing_variables():
    unconfigured = GitHubAppAuth(app_id="", private_key="")
    with pytest.raises(GitHubAppError) as exc:
        unconfigured.app_jwt()
    message = str(exc.value)
    assert "GITHUB_APP_ID" in message
    assert "GITHUB_APP_PRIVATE_KEY" in message


def test_reads_credentials_from_environment(monkeypatch, keypair):
    private_pem, _ = keypair
    monkeypatch.setenv("GITHUB_APP_ID", APP_ID)
    monkeypatch.setenv("GITHUB_APP_PRIVATE_KEY", private_pem)
    assert GitHubAppAuth().is_configured()


# -------------------------------------------------------------------- App JWT


def test_app_jwt_claims_are_accepted_by_a_verifier(auth, keypair):
    _, public_pem = keypair
    token = auth.app_jwt()

    claims = jwt.decode(token, public_pem, algorithms=["RS256"], options={"verify_aud": False})
    assert claims["iss"] == APP_ID

    now = int(utcnow().timestamp())
    # iat is backdated to absorb clock skew, so it must be in the past.
    assert claims["iat"] < now
    # GitHub hard-rejects an exp more than 10 minutes out.
    assert claims["exp"] - claims["iat"] <= 600
    assert claims["exp"] > now


def test_app_jwt_is_signed_with_rs256(auth):
    header = jwt.get_unverified_header(auth.app_jwt())
    assert header["alg"] == "RS256"


def test_app_jwt_rejects_a_malformed_private_key():
    broken = GitHubAppAuth(app_id=APP_ID, private_key="-----BEGIN PRIVATE KEY-----\nnope\n")
    with pytest.raises(GitHubAppError, match="valid RSA private key"):
        broken.app_jwt()


# ------------------------------------------------------------ PEM normalization


def test_normalize_private_key_expands_literal_escapes():
    escaped = "-----BEGIN PRIVATE KEY-----\\nabc\\n-----END PRIVATE KEY-----"
    assert "\\n" not in _normalize_private_key(escaped)
    assert _normalize_private_key(escaped).count("\n") == 2


def test_normalize_private_key_leaves_real_newlines_alone():
    real = "-----BEGIN PRIVATE KEY-----\nabc\n-----END PRIVATE KEY-----"
    assert _normalize_private_key(real) == real


def test_escaped_pem_from_env_still_signs(monkeypatch, keypair):
    """A .env-style key with literal \\n must produce a valid signature."""
    private_pem, public_pem = keypair
    monkeypatch.setenv("GITHUB_APP_ID", APP_ID)
    monkeypatch.setenv("GITHUB_APP_PRIVATE_KEY", private_pem.replace("\n", "\\n"))

    claims = jwt.decode(
        GitHubAppAuth().app_jwt(), public_pem, algorithms=["RS256"], options={"verify_aud": False}
    )
    assert claims["iss"] == APP_ID


# ------------------------------------------------------------ installation tokens


def test_installation_token_is_cached_between_calls(auth, monkeypatch):
    calls = {"n": 0}

    def fake_post(url, **kwargs):
        calls["n"] += 1
        return _FakeResponse(
            201,
            {
                "token": f"ghs_token_{calls['n']}",
                "expires_at": (utcnow() + timedelta(hours=1)).isoformat() + "Z",
            },
        )

    monkeypatch.setattr("services.github_app.httpx.post", fake_post)

    assert auth.installation_token(42) == "ghs_token_1"
    assert auth.installation_token(42) == "ghs_token_1"
    assert calls["n"] == 1, "second call should have been served from cache"


def test_force_refresh_bypasses_the_cache(auth, monkeypatch):
    calls = {"n": 0}

    def fake_post(url, **kwargs):
        calls["n"] += 1
        return _FakeResponse(
            201,
            {
                "token": f"ghs_token_{calls['n']}",
                "expires_at": (utcnow() + timedelta(hours=1)).isoformat() + "Z",
            },
        )

    monkeypatch.setattr("services.github_app.httpx.post", fake_post)

    assert auth.installation_token(42) == "ghs_token_1"
    assert auth.installation_token(42, force_refresh=True) == "ghs_token_2"
    assert calls["n"] == 2


def test_separate_installations_get_separate_tokens(auth, monkeypatch):
    def fake_post(url, **kwargs):
        installation_id = url.split("/installations/")[1].split("/")[0]
        return _FakeResponse(
            201,
            {
                "token": f"ghs_for_{installation_id}",
                "expires_at": (utcnow() + timedelta(hours=1)).isoformat() + "Z",
            },
        )

    monkeypatch.setattr("services.github_app.httpx.post", fake_post)

    assert auth.installation_token(1) == "ghs_for_1"
    assert auth.installation_token(2) == "ghs_for_2"


def test_a_token_inside_the_refresh_margin_is_reminted(auth, monkeypatch):
    """A token expiring in 2 minutes must not be handed out (margin is 5)."""
    calls = {"n": 0}

    def fake_post(url, **kwargs):
        calls["n"] += 1
        return _FakeResponse(
            201,
            {
                "token": f"ghs_token_{calls['n']}",
                "expires_at": (utcnow() + timedelta(minutes=2)).isoformat() + "Z",
            },
        )

    monkeypatch.setattr("services.github_app.httpx.post", fake_post)

    assert auth.installation_token(42) == "ghs_token_1"
    # Cached value is already inside the refresh margin, so this re-mints.
    assert auth.installation_token(42) == "ghs_token_2"
    assert calls["n"] == 2


def test_invalidate_drops_the_cached_token(auth, monkeypatch):
    calls = {"n": 0}

    def fake_post(url, **kwargs):
        calls["n"] += 1
        return _FakeResponse(
            201,
            {
                "token": f"ghs_token_{calls['n']}",
                "expires_at": (utcnow() + timedelta(hours=1)).isoformat() + "Z",
            },
        )

    monkeypatch.setattr("services.github_app.httpx.post", fake_post)

    auth.installation_token(42)
    auth.invalidate(42)
    auth.installation_token(42)
    assert calls["n"] == 2


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        (404, "not found"),
        (403, "suspended"),
        (401, "rejected the App JWT"),
        (500, "GitHub returned 500"),
    ],
)
def test_github_error_statuses_map_to_actionable_messages(auth, monkeypatch, status, expected):
    monkeypatch.setattr(
        "services.github_app.httpx.post",
        lambda url, **kwargs: _FakeResponse(status, {}, text="boom"),
    )
    with pytest.raises(GitHubAppError, match=expected):
        auth.installation_token(42)


def test_token_provider_returns_a_callable_that_refreshes(auth, monkeypatch):
    monkeypatch.setattr(
        "services.github_app.httpx.post",
        lambda url, **kwargs: _FakeResponse(
            201,
            {"token": "ghs_abc", "expires_at": (utcnow() + timedelta(hours=1)).isoformat() + "Z"},
        ),
    )
    provider = auth.token_provider(42)
    assert callable(provider)
    assert provider() == "ghs_abc"


# ------------------------------------------------------------------ expiry parsing


def test_parse_expiry_handles_z_suffixed_utc():
    parsed = _parse_expiry("2026-07-27T18:00:00Z")
    assert parsed.tzinfo is None, "must be naive to compare with time_utils.utcnow()"
    assert (parsed.year, parsed.month, parsed.day, parsed.hour) == (2026, 7, 27, 18)


def test_parse_expiry_converts_an_offset_to_utc():
    # 18:00 at +02:00 is 16:00 UTC.
    assert _parse_expiry("2026-07-27T18:00:00+02:00").hour == 16


@pytest.mark.parametrize("raw", [None, "", "not-a-date"])
def test_parse_expiry_falls_back_conservatively(raw):
    """Unusable input yields under an hour, so we re-mint early."""
    delta = _parse_expiry(raw) - utcnow()
    assert timedelta(minutes=50) < delta < timedelta(hours=1)


def test_installation_token_usability_respects_the_margin():
    soon = InstallationToken("t", utcnow() + timedelta(minutes=2))
    later = InstallationToken("t", utcnow() + timedelta(minutes=59))
    assert not soon.is_usable()
    assert later.is_usable()


# ---------------------------------------------------- GitHubService integration


def test_service_prefers_the_provider_over_the_environment(monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "env_token")
    service = GitHubService(token_provider=lambda: "provider_token")
    assert service.headers["Authorization"] == "Bearer provider_token"


def test_service_rebuilds_headers_on_every_access(monkeypatch):
    """The regression guard: a rotating token must reach the request headers.

    Headers used to be frozen in __init__, so a refreshed installation token
    was never picked up by a long-lived service instance.
    """
    tokens = iter(["first", "second"])
    service = GitHubService(token_provider=lambda: next(tokens))

    assert service.headers["Authorization"] == "Bearer first"
    assert service.headers["Authorization"] == "Bearer second"


def test_service_falls_back_to_env_when_nothing_injected(monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "env_token")
    assert GitHubService().headers["Authorization"] == "Bearer env_token"


def test_service_static_token_still_works(monkeypatch):
    """The legacy per-project PAT path stays intact until PR 5 removes it."""
    monkeypatch.setenv("GITHUB_TOKEN", "env_token")
    service = GitHubService(token="project_pat")
    assert service.is_configured()
    assert service.headers["Authorization"] == "Bearer project_pat"


def test_service_is_unconfigured_with_no_credential(monkeypatch):
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    service = GitHubService()
    assert not service.is_configured()
    assert service.headers == {}


def test_service_reports_unconfigured_when_the_provider_raises(monkeypatch):
    """A misconfigured App must read as 'not configured', not explode.

    Callers use is_configured() as a cheap precondition before doing work.
    """
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)

    def broken_provider():
        raise GitHubAppError("no key")

    assert not GitHubService(token_provider=broken_provider).is_configured()
