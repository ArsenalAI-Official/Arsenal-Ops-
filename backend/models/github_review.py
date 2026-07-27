"""GitHubReview model — code reviews submitted on pull requests.

The third activity signal, and the one the other two structurally cannot see.
Commit counts and PR counts both measure authoring; a developer who spends a
week carefully reviewing other people's work scores zero on both. Counting
reviews is what stops the metrics quietly penalising the most useful behaviour
on a team.

Keyed on GitHub's own review id, which is stable across redelivery, so a
retried `pull_request_review` webhook updates rather than double-counts.

Only `submitted` reviews are ingested — GitHub also emits `edited` and
`dismissed` actions, and a dismissed review is still a review that was done,
so dismissal updates `state` rather than deleting the row.
"""

import sys
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import BigInteger, DateTime, ForeignKey, Index, String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from time_utils import utcnow

sys.path.append("..")
from database import Base

if TYPE_CHECKING:
    from models.developer import Developer
    from models.github_pull_request import GitHubPullRequest

# GitHub review states, lowercased from the payload's SCREAMING_CASE.
REVIEW_APPROVED = "approved"
REVIEW_CHANGES_REQUESTED = "changes_requested"
REVIEW_COMMENTED = "commented"
REVIEW_DISMISSED = "dismissed"


class GitHubReview(Base):
    __tablename__ = "github_reviews"

    id: Mapped[int] = mapped_column(primary_key=True, index=True)

    # GitHub's review id. Unique so a redelivered webhook upserts.
    github_review_id: Mapped[int] = mapped_column(BigInteger, unique=True, index=True)

    pull_request_id: Mapped[int] = mapped_column(
        ForeignKey("github_pull_requests.id", ondelete="CASCADE"), index=True
    )

    reviewer_login: Mapped[str | None] = mapped_column(String(255), index=True)
    reviewer_developer_id: Mapped[int | None] = mapped_column(
        ForeignKey("developers.id", ondelete="SET NULL"), index=True
    )

    state: Mapped[str] = mapped_column(String(24), default=REVIEW_COMMENTED, index=True)
    html_url: Mapped[str | None] = mapped_column(String(500))

    submitted_at: Mapped[datetime | None] = mapped_column(DateTime, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    pull_request: Mapped["GitHubPullRequest"] = relationship("GitHubPullRequest")
    reviewer: Mapped["Developer | None"] = relationship("Developer")

    __table_args__ = (
        # The metrics query: reviews by a developer within a date window.
        Index("idx_github_review_dev_date", "reviewer_developer_id", "submitted_at"),
    )

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "github_review_id": self.github_review_id,
            "pull_request_id": self.pull_request_id,
            "reviewer_login": self.reviewer_login,
            "reviewer_developer_id": self.reviewer_developer_id,
            "state": self.state,
            "html_url": self.html_url,
            "submitted_at": self.submitted_at.isoformat() if self.submitted_at else None,
        }

    def __repr__(self) -> str:
        return (
            f"<GitHubReview {self.github_review_id} by={self.reviewer_login!r} "
            f"state={self.state!r}>"
        )
