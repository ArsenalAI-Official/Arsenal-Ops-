"""Developer activity metrics derived from ingested GitHub events.

Answers "what did this developer actually ship in this window" from three
independent signals, because no single one is honest on its own:

  * **commits** — volume of work landed, but inflated by squash-vs-merge style
    differences and by anyone who commits in small increments.
  * **PRs opened / merged** — units of completed work, but a two-week PR and a
    ten-minute one count the same.
  * **reviews given** — collaboration that the other two miss entirely, and the
    one a naive "lines of code" metric punishes people for.

All three are reported side by side and deliberately NOT combined into a single
score. A composite would imply a rate of exchange between them that does not
exist, and would immediately be gamed.

Windowing reuses `capacity_service.week_boundaries` (Saturday 00:00 → Friday
23:59 UTC) so these numbers line up with the capacity views rather than
disagreeing by a day or two.
"""

from __future__ import annotations

import logging
import sys
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func
from sqlalchemy.orm import Session

sys.path.append("..")
from models.developer import Developer
from models.github_commit import GitHubCommit
from models.github_pull_request import PR_STATE_MERGED, GitHubPullRequest
from models.github_review import GitHubReview
from services.capacity_service import week_boundaries

logger = logging.getLogger(__name__)


def _parse_ts(raw: str | None) -> datetime | None:
    if not raw:
        return None
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(UTC).replace(tzinfo=None)
    return parsed


def _branch_from_ref(ref: str | None) -> str | None:
    """`refs/heads/main` -> `main`. Tag and other refs return None."""
    if not ref or not ref.startswith("refs/heads/"):
        return None
    return ref[len("refs/heads/") :]


def _resolve_developer(db: Session, login: str | None, email: str | None) -> Developer | None:
    """Resolve a commit author to a Developer by login, then by email.

    Login is tried first because `github_username` is the field an admin
    explicitly set; email is a fallback for commits whose payload carries no
    login (common for web-UI edits and some CI bots).
    """
    if login:
        found = db.query(Developer).filter(Developer.github_username == login).first()
        if found:
            return found
    if email:
        return db.query(Developer).filter(Developer.email == email).first()
    return None


def handle_push_event(db: Session, payload: dict[str, Any]) -> dict[str, Any]:
    """Ingest the commits from a `push` webhook payload.

    Upserts on `sha` so force-pushes and overlapping pushes do not inflate
    counts. Deleted-branch pushes carry no commits and are a no-op.
    """
    repo = payload.get("repository") or {}
    repo_full_name = repo.get("full_name")
    if not repo_full_name:
        logger.warning("[github-activity] push payload missing repository.full_name")
        return {"ingested": 0, "skipped": "malformed_payload"}

    branch = _branch_from_ref(payload.get("ref"))
    commits = payload.get("commits") or []

    ingested = 0
    for commit in commits:
        sha = commit.get("id") or commit.get("sha")
        if not sha:
            continue

        existing = db.query(GitHubCommit).filter(GitHubCommit.sha == sha).first()
        if existing is not None:
            # Already counted. Refresh the branch only — a commit that later
            # lands on the default branch is more interesting than the feature
            # branch it first appeared on.
            if branch and existing.branch != branch:
                existing.branch = branch
            continue

        author = commit.get("author") or {}
        login = author.get("username")
        email = author.get("email")
        developer = _resolve_developer(db, login, email)

        db.add(
            GitHubCommit(
                sha=sha,
                repo_full_name=repo_full_name,
                branch=branch,
                message=commit.get("message"),
                html_url=commit.get("url"),
                author_login=login,
                author_email=email,
                author_developer_id=developer.id if developer else None,
                authored_at=_parse_ts(commit.get("timestamp")),
            )
        )
        ingested += 1

    db.commit()
    logger.info(
        "[github-activity] push %s (%s): ingested %s of %s commits",
        repo_full_name,
        branch,
        ingested,
        len(commits),
    )
    return {"ingested": ingested, "received": len(commits), "branch": branch}


def handle_pull_request_review_event(db: Session, payload: dict[str, Any]) -> dict[str, Any]:
    """Ingest a `pull_request_review` delivery.

    The PR row may not exist yet: reviews and `pull_request` deliveries are
    processed concurrently, so a review can land first, and webhooks enabled
    mid-flight miss the `opened` event entirely. Dropping the review in that
    case silently loses the signal reviews exist to capture — so the PR row is
    created from this payload instead. GitHub includes the full `pull_request`
    object on review events, so nothing is invented; the same upsert used for
    `pull_request` deliveries handles it, staleness guard included.
    """
    review = payload.get("review") or {}
    review_id = review.get("id")
    if not review_id:
        return {"ingested": 0, "skipped": "malformed_payload"}

    pr_payload = payload.get("pull_request") or {}
    repo = payload.get("repository") or {}
    repo_full_name = repo.get("full_name")
    pr_number = pr_payload.get("number")

    pr_row = (
        db.query(GitHubPullRequest)
        .filter(
            GitHubPullRequest.repo_full_name == repo_full_name,
            GitHubPullRequest.pr_number == pr_number,
        )
        .first()
    )
    if pr_row is None:
        # Imported here to avoid a circular import at module scope:
        # github_link does not import this module, but keeping the dependency
        # lazy matches how github_webhook dispatches into both.
        from services.github_link import upsert_pull_request

        pr_row = upsert_pull_request(db, payload)
        if pr_row is None:
            logger.info(
                "[github-activity] review %s skipped — payload carries no usable "
                "pull_request for %s#%s",
                review_id,
                repo_full_name,
                pr_number,
            )
            return {"ingested": 0, "skipped": "unknown_pull_request"}
        logger.info(
            "[github-activity] created PR row for %s#%s from a review delivery",
            repo_full_name,
            pr_number,
        )

    login = (review.get("user") or {}).get("login")
    existing = db.query(GitHubReview).filter(GitHubReview.github_review_id == review_id).first()
    if existing is None:
        existing = GitHubReview(github_review_id=review_id)
        db.add(existing)

    existing.pull_request_id = pr_row.id
    existing.reviewer_login = login
    reviewer = _resolve_developer(db, login, None)
    existing.reviewer_developer_id = reviewer.id if reviewer else None
    # GitHub sends APPROVED / CHANGES_REQUESTED / COMMENTED / DISMISSED.
    existing.state = (review.get("state") or "commented").lower()
    existing.html_url = review.get("html_url")
    existing.submitted_at = _parse_ts(review.get("submitted_at"))

    db.commit()
    return {"ingested": 1, "review_id": review_id, "state": existing.state}


def developer_activity(
    db: Session,
    developer_id: int,
    *,
    window_start: datetime | None = None,
    window_end: datetime | None = None,
) -> dict[str, Any]:
    """Return commit / PR counts for one developer over a window.

    Defaults to the current capacity week so the numbers agree with the
    capacity views. Counts are independent signals, never summed — see the
    module docstring.
    """
    if window_start is None or window_end is None:
        window_start, window_end = week_boundaries()

    commits = (
        db.query(func.count(GitHubCommit.id))
        .filter(
            GitHubCommit.author_developer_id == developer_id,
            GitHubCommit.authored_at >= window_start,
            GitHubCommit.authored_at <= window_end,
        )
        .scalar()
        or 0
    )

    prs_opened = (
        db.query(func.count(GitHubPullRequest.id))
        .filter(
            GitHubPullRequest.author_developer_id == developer_id,
            GitHubPullRequest.created_at >= window_start,
            GitHubPullRequest.created_at <= window_end,
        )
        .scalar()
        or 0
    )

    prs_merged = (
        db.query(func.count(GitHubPullRequest.id))
        .filter(
            GitHubPullRequest.author_developer_id == developer_id,
            GitHubPullRequest.state == PR_STATE_MERGED,
            GitHubPullRequest.merged_at >= window_start,
            GitHubPullRequest.merged_at <= window_end,
        )
        .scalar()
        or 0
    )

    reviews_given = (
        db.query(func.count(GitHubReview.id))
        .filter(
            GitHubReview.reviewer_developer_id == developer_id,
            GitHubReview.submitted_at >= window_start,
            GitHubReview.submitted_at <= window_end,
        )
        .scalar()
        or 0
    )

    return {
        "developer_id": developer_id,
        "window_start": window_start.isoformat(),
        "window_end": window_end.isoformat(),
        "commits": commits,
        "prs_opened": prs_opened,
        "prs_merged": prs_merged,
        "reviews_given": reviews_given,
    }


def _count_by_developer(rows: Sequence[Any]) -> dict[int, int]:
    """Fold `(developer_id, count)` aggregate rows into a plain dict.

    The NULL developer_id rows are already excluded by the queries' filters;
    the guard here is belt-and-braces so an unattributed row can never become
    a `None` key that silently matches nothing.
    """
    return {dev_id: count for dev_id, count in rows if dev_id is not None}


def team_activity(
    db: Session,
    *,
    window_start: datetime | None = None,
    window_end: datetime | None = None,
    internal_only: bool = True,
) -> list[dict[str, Any]]:
    """Per-developer activity for everyone, for the capacity/pulse views.

    Uses grouped aggregates rather than calling `developer_activity` per
    developer, which would be one query per person per metric.
    """
    if window_start is None or window_end is None:
        window_start, window_end = week_boundaries()

    devs = db.query(Developer)
    if internal_only:
        devs = devs.filter(Developer.is_external.is_(False))
    developers = devs.all()

    commit_counts = _count_by_developer(
        db.query(GitHubCommit.author_developer_id, func.count(GitHubCommit.id))
        .filter(
            GitHubCommit.author_developer_id.isnot(None),
            GitHubCommit.authored_at >= window_start,
            GitHubCommit.authored_at <= window_end,
        )
        .group_by(GitHubCommit.author_developer_id)
        .all()
    )

    opened_counts = _count_by_developer(
        db.query(GitHubPullRequest.author_developer_id, func.count(GitHubPullRequest.id))
        .filter(
            GitHubPullRequest.author_developer_id.isnot(None),
            GitHubPullRequest.created_at >= window_start,
            GitHubPullRequest.created_at <= window_end,
        )
        .group_by(GitHubPullRequest.author_developer_id)
        .all()
    )

    merged_counts = _count_by_developer(
        db.query(GitHubPullRequest.author_developer_id, func.count(GitHubPullRequest.id))
        .filter(
            GitHubPullRequest.author_developer_id.isnot(None),
            GitHubPullRequest.state == PR_STATE_MERGED,
            GitHubPullRequest.merged_at >= window_start,
            GitHubPullRequest.merged_at <= window_end,
        )
        .group_by(GitHubPullRequest.author_developer_id)
        .all()
    )

    review_counts = _count_by_developer(
        db.query(GitHubReview.reviewer_developer_id, func.count(GitHubReview.id))
        .filter(
            GitHubReview.reviewer_developer_id.isnot(None),
            GitHubReview.submitted_at >= window_start,
            GitHubReview.submitted_at <= window_end,
        )
        .group_by(GitHubReview.reviewer_developer_id)
        .all()
    )

    return [
        {
            "developer_id": dev.id,
            "developer_name": dev.name,
            "github_username": dev.github_username,
            # False when no GitHub username is set — the UI needs to show
            # "not linked" rather than a misleading zero.
            "github_linked": bool(dev.github_username),
            "commits": commit_counts.get(dev.id, 0),
            "prs_opened": opened_counts.get(dev.id, 0),
            "prs_merged": merged_counts.get(dev.id, 0),
            "reviews_given": review_counts.get(dev.id, 0),
        }
        for dev in developers
    ]
