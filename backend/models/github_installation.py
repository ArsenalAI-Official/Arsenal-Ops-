"""GitHubInstallation model — one row per GitHub App installation.

Arsenal Ops talks to GitHub as a **GitHub App**, not as a user with a
Personal Access Token. The distinction matters for how credentials live:

    App private key (env)  ->  short-lived App JWT (10 min, RS256)
                           ->  installation access token (1 hour, per install)

Only the private key is long-lived, and it lives in the environment
(`GITHUB_APP_PRIVATE_KEY`) — never in this table and never in the database.
Installation tokens are minted on demand and cached in memory by
`services/github_app.py`, so there is deliberately no token column here.
Contrast `WorkforceIntegration`, which must persist QuickBooks refresh
tokens and therefore encrypts them at rest via `workforce_crypto`; the App
model sidesteps that whole problem.

What this table IS for: knowing *which* installations exist, so a project's
repo can be resolved to the installation that has access to it. GitHub only
tells us this via the `installation` / `installation_repositories` webhook
events and the `GET /app/installations` endpoint, so we mirror it locally
rather than re-querying GitHub on every call.

Rows are created/updated by the webhook receiver and by an explicit
reconcile against `GET /app/installations`. Nothing here is admin-editable.
"""

import sys
from datetime import datetime

from sqlalchemy import BigInteger, DateTime, Index, String
from sqlalchemy.orm import Mapped, mapped_column

from time_utils import utcnow

sys.path.append("..")
from database import Base


class GitHubInstallation(Base):
    __tablename__ = "github_installations"

    id: Mapped[int] = mapped_column(primary_key=True, index=True)

    # GitHub's own installation id — the value passed to
    # POST /app/installations/{installation_id}/access_tokens. BigInteger
    # because GitHub ids are not bounded by 32 bits; unique because one
    # installation maps to exactly one row (upserted on webhook replay).
    installation_id: Mapped[int] = mapped_column(BigInteger, unique=True, index=True)

    # The org (or user) the App is installed on, e.g. "ArsenalAI-Official".
    # Denormalized from the webhook payload so repo -> installation lookup
    # does not need a GitHub round-trip.
    account_login: Mapped[str] = mapped_column(String(255), index=True)
    account_id: Mapped[int] = mapped_column(BigInteger)
    # "Organization" or "User". Kept as a plain string rather than an enum:
    # GitHub has added account types before and an unknown value should not
    # break ingestion.
    account_type: Mapped[str] = mapped_column(String(32))

    # "all" or "selected". When "selected", the App can only see the repos
    # the installer picked, and a repo miss is expected rather than an error
    # — the invite/PR-link paths need to distinguish "no access" from "bug".
    repository_selection: Mapped[str] = mapped_column(String(16), default="selected")

    # Set when an org admin suspends the install. A suspended installation
    # still exists and still emits webhooks, but token minting fails with
    # 403 — so callers must check this before assuming a token is gettable.
    suspended_at: Mapped[datetime | None] = mapped_column(DateTime)

    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)

    __table_args__ = (Index("idx_github_installation_account", "account_login"),)

    @property
    def is_active(self) -> bool:
        """True when this installation can currently mint tokens."""
        return self.suspended_at is None

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "installation_id": self.installation_id,
            "account_login": self.account_login,
            "account_type": self.account_type,
            "repository_selection": self.repository_selection,
            "suspended": self.suspended_at is not None,
            "created_at": self.created_at.isoformat() if self.created_at else None,
        }

    def __repr__(self) -> str:
        return (
            f"<GitHubInstallation installation_id={self.installation_id} "
            f"account={self.account_login!r} active={self.is_active}>"
        )
