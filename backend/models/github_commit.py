"""GitHubCommit model — individual commits ingested from `push` events.

Exists to answer "what has this developer actually shipped this week", which
the PR table alone cannot: a two-week PR is one row regardless of whether it
carries three commits or ninety.

Keyed on `sha`, which is globally unique in practice, so a redelivered or
overlapping `push` (force-push, branch re-point) upserts rather than
double-counting. That matters — activity metrics that inflate on a force-push
are worse than no metrics.

`authored_at` is GitHub's own commit timestamp rather than our ingest time, so
a repo connected today still reports last week's commits in the right week
bucket.
"""

import sys
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import DateTime, ForeignKey, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from time_utils import utcnow

sys.path.append("..")
from database import Base

if TYPE_CHECKING:
    from models.developer import Developer


class GitHubCommit(Base):
    __tablename__ = "github_commits"

    id: Mapped[int] = mapped_column(primary_key=True, index=True)

    # Full 40-char SHA. Unique because the same commit can arrive on several
    # pushes (merge, force-push, branch re-point) and must count once.
    sha: Mapped[str] = mapped_column(String(40), unique=True, index=True)

    repo_full_name: Mapped[str] = mapped_column(String(255), index=True)
    # The branch the push landed on, derived from the payload's `ref`. Kept so
    # metrics can be scoped to the default branch and ignore feature churn.
    branch: Mapped[str | None] = mapped_column(String(255), index=True)

    message: Mapped[str | None] = mapped_column(Text)
    html_url: Mapped[str | None] = mapped_column(String(500))

    # GitHub identifies commit authors by email in the push payload (there is
    # no guaranteed login), so both are stored and either may resolve a
    # Developer.
    author_login: Mapped[str | None] = mapped_column(String(255), index=True)
    author_email: Mapped[str | None] = mapped_column(String(255), index=True)
    author_developer_id: Mapped[int | None] = mapped_column(
        ForeignKey("developers.id", ondelete="SET NULL"), index=True
    )

    # Line counts are absent from push payloads (they need a per-commit API
    # call), so these stay NULL until a backfill populates them. Nullable
    # rather than defaulted to 0 so "unknown" is distinguishable from "empty".
    additions: Mapped[int | None] = mapped_column(Integer)
    deletions: Mapped[int | None] = mapped_column(Integer)

    # GitHub's commit timestamp, not our ingest time — see module docstring.
    authored_at: Mapped[datetime | None] = mapped_column(DateTime, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    author: Mapped["Developer | None"] = relationship("Developer")

    __table_args__ = (
        # The core metrics query: commits by a developer within a date window.
        Index("idx_github_commit_dev_date", "author_developer_id", "authored_at"),
        Index("idx_github_commit_repo_date", "repo_full_name", "authored_at"),
    )

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "sha": self.sha,
            "repo_full_name": self.repo_full_name,
            "branch": self.branch,
            "message": self.message,
            "html_url": self.html_url,
            "author_login": self.author_login,
            "author_developer_id": self.author_developer_id,
            "authored_at": self.authored_at.isoformat() if self.authored_at else None,
        }

    def __repr__(self) -> str:
        return f"<GitHubCommit {self.sha[:8]} repo={self.repo_full_name!r}>"
