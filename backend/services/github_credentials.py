"""Pick the right GitHub credential for a repository.

Three credential sources exist during the migration off PATs, and they are
tried in this order:

1. **App installation token** — preferred. Short-lived, scoped to the repos the
   installation can see, and nothing is stored in the database.
2. **Per-project PAT** (`Project.github_token`) — legacy. Long-lived and stored
   in plaintext, which is why it is being removed; still honoured so an install
   that has not adopted the App keeps working.
3. **`GITHUB_TOKEN`** from the environment — the original single-token model.

Resolution is by repo *owner*: an installation on `ArsenalAI-Official` covers
`ArsenalAI-Official/anything`. That is what GitHub's own scoping does, and it
avoids maintaining a per-repo mirror table just to answer "who can reach this".

`resolve_service` never raises on a missing credential — it returns a service
whose `is_configured()` is False, because every caller already branches on that
and a raise would turn a 503-worthy config gap into a 500.
"""

from __future__ import annotations

import logging
import sys
from dataclasses import dataclass

from sqlalchemy.orm import Session

sys.path.append("..")
from models.github_installation import GitHubInstallation
from services.github_app import GitHubAppError, github_app_auth
from services.github_service import GitHubService

logger = logging.getLogger(__name__)

# How the credential was obtained, surfaced in API responses so an admin can
# tell whether a project is still on the legacy PAT path.
SOURCE_APP = "github_app"
SOURCE_PROJECT_PAT = "project_token"
SOURCE_ENV = "env_token"
SOURCE_NONE = "unconfigured"


@dataclass(frozen=True)
class ResolvedCredential:
    """A GitHubService plus a label for where its credential came from."""

    service: GitHubService
    source: str
    installation_id: int | None = None

    @property
    def is_configured(self) -> bool:
        return self.source != SOURCE_NONE and self.service.is_configured()

    @property
    def uses_app(self) -> bool:
        return self.source == SOURCE_APP


def owner_of(repo_full_name: str | None) -> str | None:
    """`org/repo` -> `org`. Returns None for anything not in that shape."""
    if not repo_full_name or "/" not in repo_full_name:
        return None
    owner = repo_full_name.split("/", 1)[0].strip()
    return owner or None


def installation_for_repo(db: Session, repo_full_name: str | None) -> GitHubInstallation | None:
    """Find an active installation covering this repo's owner.

    Suspended installations are excluded: they still exist and still emit
    webhooks, but token minting fails with 403, so returning one would produce
    a confusing downstream error instead of a clean fallback.
    """
    owner = owner_of(repo_full_name)
    if not owner:
        return None
    return (
        db.query(GitHubInstallation)
        .filter(
            GitHubInstallation.account_login == owner,
            GitHubInstallation.suspended_at.is_(None),
        )
        .first()
    )


def resolve_service(
    db: Session,
    repo_full_name: str | None,
    project_token: str | None = None,
) -> ResolvedCredential:
    """Return the best available credential for `repo_full_name`.

    Args:
        repo_full_name: "owner/repo". Required to match an App installation;
            without it only the PAT paths are reachable.
        project_token: The legacy `Project.github_token`, if the project has one.
    """
    if github_app_auth.is_configured():
        installation = installation_for_repo(db, repo_full_name)
        if installation is not None:
            try:
                # Resolve once here so a misconfigured App falls back to a PAT
                # rather than failing at the first API call.
                provider = github_app_auth.token_provider(installation.installation_id)
                provider()
                return ResolvedCredential(
                    service=GitHubService(token_provider=provider),
                    source=SOURCE_APP,
                    installation_id=installation.installation_id,
                )
            except GitHubAppError as exc:
                logger.warning(
                    "[github-credentials] App token for installation %s failed (%s); "
                    "falling back to a token credential",
                    installation.installation_id,
                    exc,
                )

    if project_token:
        return ResolvedCredential(
            service=GitHubService(token=project_token), source=SOURCE_PROJECT_PAT
        )

    env_service = GitHubService()
    if env_service.is_configured():
        return ResolvedCredential(service=env_service, source=SOURCE_ENV)

    return ResolvedCredential(service=env_service, source=SOURCE_NONE)
