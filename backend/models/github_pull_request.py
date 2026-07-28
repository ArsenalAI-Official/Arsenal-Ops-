"""GitHubPullRequest model + its link table to work items.

Why many-to-many rather than a `work_item_id` column: a single PR routinely
closes several tickets ("Fixes PROJ-12, PROJ-13"), and a single ticket
routinely spans several PRs (backend, frontend, migration). Either direction
modelled as a plain FK would lose real links, so the association table
`work_item_github_prs` carries the relationship.

The PR row itself is keyed on `(repo_full_name, pr_number)` — GitHub's own
natural key — so repeated `pull_request` deliveries for the same PR upsert
one row instead of accumulating duplicates as the PR moves
opened -> synchronize -> closed.

`state` is deliberately a three-value string rather than GitHub's own two
(`open`/`closed`), because "closed" conflates merged and abandoned, and the
distinction is the entire point of the status-transition-on-merge feature.
"""

import sys
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import (
    BigInteger,
    Boolean,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Table,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from time_utils import utcnow

sys.path.append("..")
from database import Base

if TYPE_CHECKING:
    from models.developer import Developer
    from models.work_item import WorkItem

# PR lifecycle as Arsenal cares about it. GitHub reports merged PRs as
# state="closed" with merged=true; we flatten that into one value.
PR_STATE_OPEN = "open"
PR_STATE_MERGED = "merged"
PR_STATE_CLOSED = "closed"


# Association table. CASCADE on both sides: deleting a work item or a PR
# should drop the link, never orphan a row that joins to nothing.
work_item_github_prs = Table(
    "work_item_github_prs",
    Base.metadata,
    Column(
        "work_item_id",
        Integer,
        ForeignKey("work_items.id", ondelete="CASCADE"),
        primary_key=True,
    ),
    Column(
        "pull_request_id",
        Integer,
        ForeignKey("github_pull_requests.id", ondelete="CASCADE"),
        primary_key=True,
    ),
    Index("idx_wi_github_pr_pr", "pull_request_id"),
)


class GitHubPullRequest(Base):
    __tablename__ = "github_pull_requests"

    id: Mapped[int] = mapped_column(primary_key=True, index=True)

    # GitHub's natural key for a PR. UNIQUE together so redelivered
    # pull_request events upsert rather than duplicate.
    repo_full_name: Mapped[str] = mapped_column(String(255), index=True)  # "org/repo"
    pr_number: Mapped[int] = mapped_column(Integer)

    # GitHub's own numeric id, kept for API calls that prefer it over the
    # per-repo number. Not the primary key: the (repo, number) pair is what
    # webhook payloads and branch names actually carry.
    github_id: Mapped[int | None] = mapped_column(BigInteger)

    title: Mapped[str | None] = mapped_column(Text)
    # The PR description. Stored because it is scanned for work-item keys —
    # "Fixes PROJ-12" in a description is the most common way people reference
    # a ticket, and matching only on branch name and title silently missed it.
    # Text, not String(n): PR templates and pasted logs routinely run long.
    body: Mapped[str | None] = mapped_column(Text)
    html_url: Mapped[str | None] = mapped_column(String(500))
    state: Mapped[str] = mapped_column(String(16), default=PR_STATE_OPEN, index=True)
    draft: Mapped[bool] = mapped_column(Boolean, default=False)

    # The PR author's GitHub login, plus the Developer it resolved to when
    # one matches on `Developer.github_username`. The login is always stored
    # even when resolution fails, so an unmapped contributor is still visible
    # rather than silently dropped.
    author_login: Mapped[str | None] = mapped_column(String(255), index=True)
    author_developer_id: Mapped[int | None] = mapped_column(
        ForeignKey("developers.id", ondelete="SET NULL"), index=True
    )

    head_ref: Mapped[str | None] = mapped_column(String(255))  # branch the PR is from
    base_ref: Mapped[str | None] = mapped_column(String(255))  # branch it targets

    merged_at: Mapped[datetime | None] = mapped_column(DateTime)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime)

    # GitHub's own `pull_request.updated_at` from the delivery that last wrote
    # this row — NOT our write time (that's `updated_at` below). It exists to
    # order concurrent deliveries: GitHub processes webhooks in parallel, so a
    # PR's `opened` and `closed` events can be handled out of order and the
    # older payload would otherwise clobber the newer state back to `open`.
    # Any delivery whose payload is older than this value is treated as stale.
    event_updated_at: Mapped[datetime | None] = mapped_column(DateTime)

    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)

    work_items: Mapped[list["WorkItem"]] = relationship(
        "WorkItem",
        secondary=work_item_github_prs,
        back_populates="github_pull_requests",
        lazy="selectin",
    )
    author: Mapped["Developer | None"] = relationship("Developer")

    __table_args__ = (
        UniqueConstraint("repo_full_name", "pr_number", name="uq_github_pr_repo_number"),
        Index("idx_github_pr_state", "state", "updated_at"),
    )

    @property
    def is_merged(self) -> bool:
        return self.state == PR_STATE_MERGED

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "repo_full_name": self.repo_full_name,
            "pr_number": self.pr_number,
            "title": self.title,
            "html_url": self.html_url,
            "state": self.state,
            "draft": self.draft,
            "author_login": self.author_login,
            "author_developer_id": self.author_developer_id,
            "head_ref": self.head_ref,
            "base_ref": self.base_ref,
            "merged_at": self.merged_at.isoformat() if self.merged_at else None,
            "closed_at": self.closed_at.isoformat() if self.closed_at else None,
        }

    def __repr__(self) -> str:
        return f"<GitHubPullRequest {self.repo_full_name}#{self.pr_number} state={self.state!r}>"
