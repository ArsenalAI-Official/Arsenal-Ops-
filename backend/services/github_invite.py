"""Send repo collaborator invitations and record what happened.

Wraps `GitHubService.send_invitation` so every attempt lands in
`github_invitations` and on the project activity feed. The point is that
pressing "Invite" twice is safe and informative: the second press can tell you
"already invited" or "already a collaborator" instead of silently repeating a
request whose outcome nobody recorded.

Status mapping follows what GitHub actually returns:

    201  invitation created        -> pending
    204  already a collaborator    -> already_member
    404  repo missing / no access   -> failed
    422  bad user or dup invite    -> failed

`GitHubService.send_invitation` already flattens those into
`{"success": bool, "message": str}`, so this module keys off `success` plus the
message text rather than re-issuing the HTTP call.
"""

from __future__ import annotations

import logging
import sys
from typing import Any

from sqlalchemy.orm import Session

sys.path.append("..")
from models.activity_log import ActivityLog
from models.developer import Developer
from models.github_invitation import (
    INVITE_ALREADY_MEMBER,
    INVITE_FAILED,
    INVITE_PENDING,
    INVITE_REVOKED,
    GitHubInvitation,
)
from services.github_credentials import ResolvedCredential

logger = logging.getLogger(__name__)


def _upsert_invitation(
    db: Session,
    *,
    project_id: int,
    developer: Developer | None,
    github_username: str,
    repo_full_name: str,
    role: str,
    status: str,
    error: str | None,
    credential_source: str,
    github_invitation_id: int | None,
) -> GitHubInvitation:
    """One row per (project, username); re-invites update it in place."""
    row = (
        db.query(GitHubInvitation)
        .filter(
            GitHubInvitation.project_id == project_id,
            GitHubInvitation.github_username == github_username,
        )
        .first()
    )
    if row is None:
        row = GitHubInvitation(
            project_id=project_id,
            github_username=github_username,
        )
        db.add(row)

    row.developer_id = developer.id if developer else None
    row.repo_full_name = repo_full_name
    row.role = role
    row.status = status
    row.error = error
    row.credential_source = credential_source
    if github_invitation_id is not None:
        row.github_invitation_id = github_invitation_id
    return row


def invite_developers(
    db: Session,
    *,
    project_id: int,
    repo_full_name: str,
    developers: list[Developer],
    credential: ResolvedCredential,
    role: str = "push",
    actor_user_id: int | None = None,
) -> dict[str, Any]:
    """Invite each developer to the repo, recording every outcome.

    Developers without a `github_username` are reported separately rather than
    counted as failures — that is an Arsenal data gap, not a GitHub error, and
    conflating them makes the failure count useless.
    """
    invitable = [d for d in developers if d.github_username]
    missing = [d for d in developers if not d.github_username]

    if not credential.is_configured:
        return {
            "success": False,
            "message": (
                "No usable GitHub credential. Install the GitHub App on the repo's "
                "organization, or set GITHUB_TOKEN."
            ),
            "credential_source": credential.source,
            "total": 0,
            "successful": 0,
            "failed": 0,
            "results": [],
            "developers_without_github": [{"id": d.id, "name": d.name} for d in missing],
        }

    results: list[dict[str, Any]] = []
    for developer in invitable:
        username = developer.github_username
        assert username is not None  # guarded by the `invitable` filter above

        outcome = credential.service.send_invitation(repo_full_name, username, role)
        message = outcome.get("message") or ""

        if not outcome.get("success"):
            status = INVITE_FAILED
            error: str | None = message
        elif "already a collaborator" in message:
            status = INVITE_ALREADY_MEMBER
            error = None
        else:
            status = INVITE_PENDING
            error = None

        _upsert_invitation(
            db,
            project_id=project_id,
            developer=developer,
            github_username=username,
            repo_full_name=repo_full_name,
            role=role,
            status=status,
            error=error,
            credential_source=credential.source,
            github_invitation_id=outcome.get("invitation_id"),
        )

        results.append(
            {
                "developer_id": developer.id,
                "username": username,
                "status": status,
                "success": bool(outcome.get("success")),
                "message": message,
            }
        )

    successful = sum(1 for r in results if r["success"])
    failed = len(results) - successful

    db.add(
        ActivityLog(
            project_id=project_id,
            user_id=actor_user_id,
            action="github_invitations_sent",
            entity_type="project",
            entity_id=project_id,
            title=f"Invited {successful} of {len(results)} developers to {repo_full_name}",
            details={
                "repo": repo_full_name,
                "role": role,
                "credential_source": credential.source,
                "successful": successful,
                "failed": failed,
                "results": results,
            },
        )
    )
    db.commit()

    logger.info(
        "[github-invite] %s: %s ok / %s failed via %s",
        repo_full_name,
        successful,
        failed,
        credential.source,
    )

    return {
        "success": failed == 0,
        "credential_source": credential.source,
        "uses_app": credential.uses_app,
        "total": len(results),
        "successful": successful,
        "failed": failed,
        "results": results,
        "developers_without_github": [{"id": d.id, "name": d.name} for d in missing],
    }


def revoke_invitation(
    db: Session,
    *,
    invitation: GitHubInvitation,
    credential: ResolvedCredential,
    actor_user_id: int | None = None,
) -> dict[str, Any]:
    """Withdraw an outstanding invitation on GitHub, then locally.

    Only `pending` invitations can be revoked — an accepted one means the user
    is already a collaborator, which is a removal, not a revocation, and is a
    deliberately separate action.
    """
    if invitation.status != INVITE_PENDING:
        return {
            "success": False,
            "message": f"Only pending invitations can be revoked (this one is {invitation.status}).",
        }

    if not credential.is_configured:
        return {"success": False, "message": "No usable GitHub credential."}

    if invitation.github_invitation_id is None:
        # GitHub only returns an invitation id on a 201. Without it there is
        # nothing to DELETE, so mark it revoked locally and say so plainly.
        invitation.status = INVITE_REVOKED
        db.commit()
        return {
            "success": True,
            "message": "Marked revoked locally; GitHub issued no invitation id to withdraw.",
        }

    import httpx

    url = (
        f"{credential.service.api_base}/repos/{invitation.repo_full_name}"
        f"/invitations/{invitation.github_invitation_id}"
    )
    try:
        response = httpx.delete(url, headers=credential.service.headers, timeout=30)
    except httpx.RequestError as exc:
        return {"success": False, "message": f"Network error reaching GitHub: {exc}"}

    # 204 is success; 404 means GitHub already dropped it, which is the same
    # end state from Arsenal's point of view.
    if response.status_code not in (204, 404):
        return {
            "success": False,
            "message": f"GitHub returned {response.status_code}: {response.text}",
        }

    invitation.status = INVITE_REVOKED
    db.add(
        ActivityLog(
            project_id=invitation.project_id,
            user_id=actor_user_id,
            action="github_invitation_revoked",
            entity_type="project",
            entity_id=invitation.project_id,
            title=f"Revoked {invitation.github_username}'s invitation to {invitation.repo_full_name}",
            details={
                "repo": invitation.repo_full_name,
                "github_username": invitation.github_username,
            },
        )
    )
    db.commit()
    return {"success": True, "message": f"Revoked invitation for {invitation.github_username}."}


def invitation_summary(db: Session, project_id: int) -> dict[str, Any]:
    """Counts by status for a project, for the GitHub status endpoint."""
    rows = db.query(GitHubInvitation).filter(GitHubInvitation.project_id == project_id).all()
    counts: dict[str, int] = {}
    for row in rows:
        counts[row.status] = counts.get(row.status, 0) + 1
    return {
        "total": len(rows),
        "by_status": counts,
        "pending": counts.get(INVITE_PENDING, 0),
        "invitations": [row.to_dict() for row in rows],
    }
