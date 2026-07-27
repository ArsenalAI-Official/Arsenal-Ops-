"""GitHubInvitation model — audit trail for repo collaborator invitations.

Before this table, `GET /projects/{id}/github-status` reported
`sent_count: 0  # TODO` because nothing recorded what had been sent. That made
the invite button unsafe to press twice: an admin had no way to know whether
the first click worked, and GitHub's own 422 for "already invited" is
indistinguishable from "that user does not exist".

One row per (project, github_username) pair — re-inviting the same person
updates the existing row rather than appending, so the table answers "what is
this person's current state" instead of forcing callers to reduce a history.
The full attempt history lives in ActivityLog.

`status` mirrors what we last observed from GitHub, not what we wish were true:
a `failed` row keeps its error so the UI can show why rather than silently
showing nothing.
"""

import sys
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import BigInteger, DateTime, ForeignKey, Index, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from time_utils import utcnow

sys.path.append("..")
from database import Base

if TYPE_CHECKING:
    from models.developer import Developer
    from models.project import Project

# Invitation lifecycle.
INVITE_PENDING = "pending"  # GitHub accepted it; the user has not acted yet
INVITE_ACCEPTED = "accepted"  # user is now a collaborator
INVITE_ALREADY_MEMBER = "already_member"  # GitHub returned 204 — nothing to do
INVITE_FAILED = "failed"  # GitHub rejected it; see `error`
INVITE_REVOKED = "revoked"  # withdrawn from Arsenal


class GitHubInvitation(Base):
    __tablename__ = "github_invitations"

    id: Mapped[int] = mapped_column(primary_key=True, index=True)

    project_id: Mapped[int] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), index=True
    )
    # Nullable: an invite can outlive the Developer row it was created from,
    # and the github_username below is the value that actually identifies the
    # invitee on GitHub's side.
    developer_id: Mapped[int | None] = mapped_column(
        ForeignKey("developers.id", ondelete="SET NULL"), index=True
    )

    github_username: Mapped[str] = mapped_column(String(255), index=True)
    repo_full_name: Mapped[str] = mapped_column(String(255), index=True)
    # The permission requested, e.g. "push", "pull", "admin". Recorded because
    # a re-invite at a different level is a meaningful change.
    role: Mapped[str] = mapped_column(String(32), default="push")

    status: Mapped[str] = mapped_column(String(24), default=INVITE_PENDING, index=True)
    # GitHub's invitation id, when it issued one (201 responses only). Needed to
    # revoke via DELETE /repos/{repo}/invitations/{id}.
    github_invitation_id: Mapped[int | None] = mapped_column(BigInteger)
    # Populated on INVITE_FAILED. Text because GitHub error bodies are verbose.
    error: Mapped[str | None] = mapped_column(Text)

    # Which credential sent it — see services/github_credentials. Kept so an
    # admin can tell which projects are still on the legacy PAT path.
    credential_source: Mapped[str | None] = mapped_column(String(24))

    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)

    project: Mapped["Project"] = relationship("Project")
    developer: Mapped["Developer | None"] = relationship("Developer")

    __table_args__ = (
        UniqueConstraint("project_id", "github_username", name="uq_github_invitation_project_user"),
        Index("idx_github_invitation_status", "project_id", "status"),
    )

    @property
    def is_outstanding(self) -> bool:
        """True when this invite is waiting on the invitee."""
        return self.status == INVITE_PENDING

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "project_id": self.project_id,
            "developer_id": self.developer_id,
            "github_username": self.github_username,
            "repo_full_name": self.repo_full_name,
            "role": self.role,
            "status": self.status,
            "error": self.error,
            "credential_source": self.credential_source,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
        }

    def __repr__(self) -> str:
        return (
            f"<GitHubInvitation {self.github_username}@{self.repo_full_name} "
            f"status={self.status!r}>"
        )
