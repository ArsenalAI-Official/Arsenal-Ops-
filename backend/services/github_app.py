"""GitHub App authentication — App JWT minting and installation tokens.

GitHub App auth is a two-hop dance, and both hops have hard constraints
that shape this module:

1. **App JWT** — signed with the App's RSA private key (RS256). GitHub caps
   its lifetime at 10 minutes and rejects a future `iat`, so we backdate
   `iat` by 60s to absorb clock skew between us and GitHub. This JWT can
   only call `/app/*` endpoints; it cannot touch repo data.

2. **Installation access token** — obtained by POSTing the App JWT to
   `/app/installations/{id}/access_tokens`. Valid 1 hour, scoped to that
   installation's repos. This is what actually reads PRs and sends invites.

Installation tokens are cached in memory keyed by installation id and
refreshed early (see `_REFRESH_MARGIN`) so a request never picks up a token
that expires mid-flight. Nothing is persisted: a process restart just
re-mints, which is cheap and avoids storing a credential at rest at all.

Configuration (all from the environment):

    GITHUB_APP_ID           numeric App id from the App's settings page
    GITHUB_APP_PRIVATE_KEY  the RSA private key PEM
    GITHUB_WEBHOOK_SECRET   consumed by routers/github_webhook.py, not here

The PEM is accepted either verbatim (real newlines) or with literal ``\\n``
escapes, because most secret managers and `.env` loaders cannot carry raw
newlines in a value. `python-jose[cryptography]` is already a dependency, so
RS256 signing needs no new package.
"""

import os
import threading
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import httpx
from jose import jwt

from time_utils import utcnow

GITHUB_API_BASE = "https://api.github.com"
API_VERSION = "2022-11-28"

# GitHub rejects App JWTs with an `exp` more than 10 minutes out. 9 minutes
# leaves headroom without risking a boundary rejection.
_JWT_TTL = timedelta(minutes=9)
# GitHub rejects a JWT whose `iat` is in the future relative to its clock.
_JWT_BACKDATE = timedelta(seconds=60)
# Re-mint an installation token this far before its stated expiry so a
# long-running request cannot start with a token that dies mid-call.
_REFRESH_MARGIN = timedelta(minutes=5)


class GitHubAppError(RuntimeError):
    """Raised when the App is misconfigured or GitHub refuses to issue a token."""


@dataclass(frozen=True)
class InstallationToken:
    """An installation access token and the instant it stops being valid."""

    token: str
    expires_at: datetime  # naive UTC, matching time_utils.utcnow()

    def is_usable(self, *, margin: timedelta = _REFRESH_MARGIN) -> bool:
        return utcnow() + margin < self.expires_at


def _normalize_private_key(raw: str) -> str:
    r"""Return a PEM with real newlines.

    Secret stores and ``.env`` files routinely deliver the key with literal
    ``\n`` two-character sequences instead of newlines; RS256 signing fails
    with an opaque error if we hand that through unchanged.
    """
    key = raw.strip()
    if "\\n" in key and "\n" not in key:
        key = key.replace("\\n", "\n")
    return key


class GitHubAppAuth:
    """Mints App JWTs and caches per-installation access tokens.

    Safe to use as a module-level singleton: the token cache is guarded by a
    lock because FastAPI serves requests from a thread pool and two
    concurrent callers could otherwise mint duplicate tokens for the same
    installation.
    """

    def __init__(
        self,
        app_id: str | None = None,
        private_key: str | None = None,
        api_base: str = GITHUB_API_BASE,
    ):
        self._app_id = app_id if app_id is not None else os.getenv("GITHUB_APP_ID")
        raw_key = private_key if private_key is not None else os.getenv("GITHUB_APP_PRIVATE_KEY")
        self._private_key = _normalize_private_key(raw_key) if raw_key else None
        self.api_base = api_base

        self._token_cache: dict[int, InstallationToken] = {}
        self._lock = threading.Lock()

    def is_configured(self) -> bool:
        """True when both the App id and private key are present."""
        return bool(self._app_id and self._private_key)

    def _require_config(self) -> tuple[str, str]:
        """Return ``(app_id, private_key)`` or raise if either is missing.

        Returns the pair rather than just asserting so callers get values the
        type checker knows are non-None — ``is_configured()`` alone does not
        narrow the optional attributes.
        """
        if not self._app_id or not self._private_key:
            missing = [
                name
                for name, value in (
                    ("GITHUB_APP_ID", self._app_id),
                    ("GITHUB_APP_PRIVATE_KEY", self._private_key),
                )
                if not value
            ]
            raise GitHubAppError(
                f"GitHub App is not configured. Missing: {', '.join(missing)}. "
                "Register the App under the org's Developer settings and set these "
                "in the environment."
            )
        return self._app_id, self._private_key

    def app_jwt(self) -> str:
        """Return a freshly signed App JWT.

        Not cached: signing is cheap relative to an HTTP round-trip, and a
        cached JWT is one more thing that can be stale at the 10-minute edge.
        """
        app_id, private_key = self._require_config()
        now = utcnow()
        claims = {
            "iat": int((now - _JWT_BACKDATE).timestamp()),
            "exp": int((now + _JWT_TTL).timestamp()),
            "iss": app_id,
        }
        try:
            return jwt.encode(claims, private_key, algorithm="RS256")
        except Exception as exc:  # jose raises a variety of key-parsing errors
            raise GitHubAppError(
                f"Could not sign the App JWT — check that GITHUB_APP_PRIVATE_KEY is a "
                f"valid RSA private key PEM: {exc}"
            ) from exc

    def installation_token(self, installation_id: int, *, force_refresh: bool = False) -> str:
        """Return a usable installation access token, minting one if needed.

        Args:
            installation_id: GitHub's installation id.
            force_refresh: Bypass the cache. Used after a 401 from the API,
                which means GitHub invalidated the token ahead of its stated
                expiry (App permission change, key rotation, suspension).
        """
        self._require_config()

        with self._lock:
            if not force_refresh:
                cached = self._token_cache.get(installation_id)
                if cached and cached.is_usable():
                    return cached.token

            minted = self._mint_installation_token(installation_id)
            self._token_cache[installation_id] = minted
            return minted.token

    def _mint_installation_token(self, installation_id: int) -> InstallationToken:
        url = f"{self.api_base}/app/installations/{installation_id}/access_tokens"
        headers = {
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {self.app_jwt()}",
            "X-GitHub-Api-Version": API_VERSION,
        }

        try:
            response = httpx.post(url, headers=headers, timeout=30)
        except httpx.RequestError as exc:
            raise GitHubAppError(f"Network error reaching GitHub: {exc}") from exc

        if response.status_code == 201:
            payload = response.json()
            return InstallationToken(
                token=payload["token"],
                expires_at=_parse_expiry(payload.get("expires_at")),
            )

        # 404 also covers "the App exists but is not installed here", which is
        # the common operator mistake and worth calling out by name.
        if response.status_code == 404:
            raise GitHubAppError(
                f"Installation {installation_id} not found. The App may have been "
                "uninstalled, or GITHUB_APP_ID may belong to a different App."
            )
        if response.status_code == 403:
            raise GitHubAppError(
                f"Installation {installation_id} is suspended — an org admin must "
                "unsuspend it before Arsenal Ops can act on its repos."
            )
        if response.status_code == 401:
            raise GitHubAppError(
                "GitHub rejected the App JWT (401). Either GITHUB_APP_PRIVATE_KEY does "
                "not match GITHUB_APP_ID, or this server's clock is skewed."
            )
        raise GitHubAppError(
            f"GitHub returned {response.status_code} minting a token for installation "
            f"{installation_id}: {response.text}"
        )

    def invalidate(self, installation_id: int) -> None:
        """Drop a cached token — call when GitHub reports it is no longer good."""
        with self._lock:
            self._token_cache.pop(installation_id, None)

    def token_provider(self, installation_id: int):
        """Return a zero-arg callable yielding a fresh token for this install.

        This is the seam `GitHubService` consumes so it never holds a token
        directly. Because the callable re-checks the cache on every call, a
        long-lived service instance keeps working across token expiry.
        """

        def provider() -> str:
            return self.installation_token(installation_id)

        return provider

    def list_installations(self) -> list[dict]:
        """Fetch every installation of this App, for reconciling the local table."""
        self._require_config()
        headers = {
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {self.app_jwt()}",
            "X-GitHub-Api-Version": API_VERSION,
        }
        try:
            response = httpx.get(
                f"{self.api_base}/app/installations",
                headers=headers,
                params={"per_page": 100},
                timeout=30,
            )
        except httpx.RequestError as exc:
            raise GitHubAppError(f"Network error reaching GitHub: {exc}") from exc

        if response.status_code != 200:
            raise GitHubAppError(
                f"GitHub returned {response.status_code} listing installations: {response.text}"
            )
        return response.json()


def _parse_expiry(raw: str | None) -> datetime:
    """Parse GitHub's ISO-8601 `expires_at` into a naive-UTC datetime.

    Every DateTime in this codebase is naive UTC (see `time_utils`), so the
    tz-aware value GitHub sends must be flattened or later comparisons raise
    TypeError. Falls back to a conservative 55 minutes if the field is absent
    or unparseable — shorter than the real 1-hour life, so we re-mint early
    rather than trusting a token past its end.
    """
    fallback = utcnow() + timedelta(minutes=55)
    if not raw:
        return fallback
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return fallback
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(UTC).replace(tzinfo=None)
    return parsed


# Module-level singleton, mirroring `github_service` in services/github_service.py.
github_app_auth = GitHubAppAuth()
