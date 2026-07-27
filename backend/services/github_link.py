"""Link GitHub pull requests to Arsenal work items.

The linking rule: a PR references a ticket when the ticket's `key` (e.g.
`PROJ-123`) appears in the PR's **branch name, title, or body**. Branch name
matters most — it is the one place developers reliably put the key, because
they typed it when they created the branch.

Two design points worth stating, because both are easy to get wrong:

**The regex is intentionally loose; the database is the validator.** A pattern
tight enough to reject `UTF-8`, `react-18`, and `top-10` while accepting every
real key shape does not exist. So `extract_candidate_keys` over-matches on
purpose and `resolve_work_items` throws away anything that is not an actual
`WorkItem.key`. False positives cost one indexed query; false negatives lose
a link silently, which is worse.

**Merged is not closed.** GitHub reports a merged PR as `state="closed"` with
`merged=true`. Flattening those into one value would make the
transition-on-merge feature impossible, so `_resolve_state` separates them.
"""

from __future__ import annotations

import logging
import os
import re
import sys
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.orm import Session

sys.path.append("..")
from models.activity_log import ActivityLog
from models.developer import Developer
from models.github_pull_request import (
    PR_STATE_CLOSED,
    PR_STATE_MERGED,
    PR_STATE_OPEN,
    GitHubPullRequest,
)
from models.work_item import WorkItem, WorkItemStatus

logger = logging.getLogger(__name__)

# Matches a work-item-key-shaped token: letters, a hyphen, digits. The
# surrounding guards stop it matching inside a longer token (`xxPROJ-123`,
# `PROJ-123abc`) while still allowing the separators branches actually use:
#   feature/PROJ-123-add-thing   fix_PROJ-123   PROJ-123/wip
_KEY_PATTERN = re.compile(r"(?<![A-Za-z0-9])([A-Za-z][A-Za-z0-9]*-\d+)(?![A-Za-z0-9])")

# Status a linked work item moves to when its PR merges. `in_review` rather
# than `done` on purpose: a merge means the code landed, not that the work was
# verified, and auto-closing a ticket takes a judgement call away from a human.
# Override with GITHUB_MERGE_TRANSITION_STATUS, or set it empty to disable
# transitions entirely.
_DEFAULT_MERGE_STATUS = WorkItemStatus.IN_REVIEW.value

# Statuses that a merge should not move a ticket out of. Moving an already-done
# ticket backwards into review is never what anyone wants.
_TERMINAL_STATUSES = frozenset({WorkItemStatus.DONE.value})


def merge_transition_status() -> str | None:
    """Return the status a merge moves a ticket to, or None if disabled."""
    raw = os.getenv("GITHUB_MERGE_TRANSITION_STATUS")
    if raw is None:
        return _DEFAULT_MERGE_STATUS
    raw = raw.strip()
    if not raw:
        return None  # explicitly disabled
    valid = {s.value for s in WorkItemStatus}
    if raw not in valid:
        logger.warning(
            "[github-link] GITHUB_MERGE_TRANSITION_STATUS=%r is not one of %s; falling back to %s",
            raw,
            sorted(valid),
            _DEFAULT_MERGE_STATUS,
        )
        return _DEFAULT_MERGE_STATUS
    return raw


def extract_candidate_keys(*texts: str | None) -> set[str]:
    """Return every work-item-key-shaped token found across the given texts.

    Over-matches by design — see the module docstring. Results are uppercased
    so a `proj-123` branch resolves against a `PROJ-123` key.
    """
    found: set[str] = set()
    for text in texts:
        if not text:
            continue
        for match in _KEY_PATTERN.finditer(text):
            found.add(match.group(1).upper())
    return found


def resolve_work_items(db: Session, candidates: set[str]) -> list[WorkItem]:
    """Filter candidate keys down to work items that actually exist.

    Queries both the uppercased and as-found spellings so the indexed `key`
    column is used rather than a `func.upper()` wrapper that would force a
    scan.
    """
    if not candidates:
        return []
    spellings = candidates | {c.lower() for c in candidates}
    return db.query(WorkItem).filter(WorkItem.key.in_(spellings)).all()


def _resolve_state(pr: dict[str, Any]) -> str:
    """Flatten GitHub's state+merged pair into Arsenal's three-value state."""
    if pr.get("merged_at") or pr.get("merged"):
        return PR_STATE_MERGED
    if pr.get("state") == "closed":
        return PR_STATE_CLOSED
    return PR_STATE_OPEN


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


def _resolve_author(db: Session, login: str | None) -> Developer | None:
    """Map a GitHub login to a Developer, if one claims that username."""
    if not login:
        return None
    return db.query(Developer).filter(Developer.github_username == login).first()


def upsert_pull_request(db: Session, payload: dict[str, Any]) -> GitHubPullRequest | None:
    """Create or update the PR row for a `pull_request` webhook payload.

    Returns None when the payload is not shaped like a pull_request event,
    rather than raising — the caller is a webhook dispatcher that must record
    a malformed delivery, not crash on it.
    """
    pr = payload.get("pull_request") or {}
    repo = payload.get("repository") or {}
    repo_full_name = repo.get("full_name")
    pr_number = pr.get("number")

    if not repo_full_name or not pr_number:
        logger.warning("[github-link] pull_request payload missing repo or number")
        return None

    row = (
        db.query(GitHubPullRequest)
        .filter(
            GitHubPullRequest.repo_full_name == repo_full_name,
            GitHubPullRequest.pr_number == pr_number,
        )
        .first()
    )
    if row is None:
        row = GitHubPullRequest(repo_full_name=repo_full_name, pr_number=pr_number)
        db.add(row)

    head = pr.get("head") or {}
    base = pr.get("base") or {}
    author = _resolve_author(db, (pr.get("user") or {}).get("login"))

    row.github_id = pr.get("id")
    row.title = pr.get("title")
    row.html_url = pr.get("html_url")
    row.state = _resolve_state(pr)
    row.draft = bool(pr.get("draft"))
    row.author_login = (pr.get("user") or {}).get("login")
    row.author_developer_id = author.id if author else None
    row.head_ref = head.get("ref")
    row.base_ref = base.get("ref")
    row.merged_at = _parse_ts(pr.get("merged_at"))
    row.closed_at = _parse_ts(pr.get("closed_at"))

    db.flush()
    return row


def sync_links(db: Session, row: GitHubPullRequest) -> list[WorkItem]:
    """Recompute which work items this PR references and attach them.

    Links are additive: a key removed from a PR title later does not unlink,
    because the branch that produced the work is still the branch that
    produced the work. Unlinking is an explicit user action, not a side
    effect of an edit.
    """
    candidates = extract_candidate_keys(row.head_ref, row.title)
    matched = resolve_work_items(db, candidates)

    existing_ids = {wi.id for wi in row.work_items}
    for work_item in matched:
        if work_item.id not in existing_ids:
            row.work_items.append(work_item)
    db.flush()
    return matched


def apply_merge_transition(db: Session, row: GitHubPullRequest) -> list[WorkItem]:
    """Move linked work items forward when their PR merged.

    Returns the items actually transitioned. Skips anything already in a
    terminal status, and skips entirely when transitions are disabled.
    """
    if not row.is_merged:
        return []
    target = merge_transition_status()
    if not target:
        return []

    moved: list[WorkItem] = []
    for work_item in row.work_items:
        if work_item.status in _TERMINAL_STATUSES or work_item.status == target:
            continue
        previous = work_item.status
        work_item.status = target
        moved.append(work_item)
        _log_activity(
            db,
            work_item,
            action="github_pr_merged",
            title=f"{row.repo_full_name}#{row.pr_number} merged — {previous} → {target}",
            details={
                "pr_number": row.pr_number,
                "repo": row.repo_full_name,
                "html_url": row.html_url,
                "author_login": row.author_login,
                "old_status": previous,
                "new_status": target,
            },
        )
    db.flush()
    return moved


def _log_activity(
    db: Session,
    work_item: WorkItem,
    *,
    action: str,
    title: str,
    details: dict[str, Any],
) -> None:
    """Record a GitHub-sourced event on the project activity feed.

    `user_id` is left NULL — the actor is a GitHub account, and Developer is
    not the same entity as the User that ActivityLog.user_id references, so
    inventing a mapping here would be wrong. `to_dict()` renders a NULL user
    as "System"; the GitHub login travels in `details` instead.
    """
    db.add(
        ActivityLog(
            project_id=work_item.project_id,
            user_id=None,
            action=action,
            entity_type="work_item",
            entity_id=work_item.id,
            title=title,
            details=details,
        )
    )


def handle_pull_request_event(db: Session, payload: dict[str, Any]) -> dict[str, Any]:
    """Full `pull_request` handler: upsert, link, then transition on merge.

    Returns a small summary for the webhook row / logs.
    """
    row = upsert_pull_request(db, payload)
    if row is None:
        return {"linked": 0, "transitioned": 0, "skipped": "malformed_payload"}

    linked = sync_links(db, row)
    moved = apply_merge_transition(db, row)
    db.commit()

    logger.info(
        "[github-link] %s#%s (%s): linked=%s transitioned=%s",
        row.repo_full_name,
        row.pr_number,
        row.state,
        [wi.key for wi in linked],
        [wi.key for wi in moved],
    )
    return {
        "pull_request_id": row.id,
        "state": row.state,
        "linked": [wi.key for wi in linked],
        "transitioned": [wi.key for wi in moved],
    }
