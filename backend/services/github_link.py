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

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

sys.path.append("..")
from models.activity_log import ActivityLog
from models.developer import Developer
from models.github_pull_request import (
    PR_STATE_CLOSED,
    PR_STATE_MERGED,
    PR_STATE_OPEN,
    GitHubPullRequest,
    work_item_github_prs,
)
from models.work_item import WorkItem, WorkItemStatus

logger = logging.getLogger(__name__)

# Matches a work-item-key-shaped token: letters, a hyphen, digits. The
# surrounding guards stop it matching inside a longer token (`xxPROJ-123`,
# `PROJ-123abc`) while still allowing the separators branches actually use:
#   feature/PROJ-123-add-thing   fix_PROJ-123   PROJ-123/wip
_KEY_PATTERN = re.compile(r"(?<![A-Za-z0-9])([A-Za-z][A-Za-z0-9]*-\d+)(?![A-Za-z0-9])")

# Upper bound on distinct candidate keys pulled out of one payload. PR bodies
# are unbounded and can carry pasted logs or dependency lists; without a cap a
# pathological one would build an enormous IN clause. Far above any real PR.
_MAX_CANDIDATE_KEYS = 50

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

    Capped at `_MAX_CANDIDATE_KEYS`. PR descriptions are unbounded and can
    contain pasted logs or dependency dumps, which would otherwise produce a
    huge `IN (...)` in `resolve_work_items`. The cap is far above any real PR,
    so hitting it means the input is pathological — logged loudly rather than
    silently truncated, because dropping a key loses a link.
    """
    found: set[str] = set()
    for text in texts:
        if not text:
            continue
        for match in _KEY_PATTERN.finditer(text):
            found.add(match.group(1).upper())
            if len(found) >= _MAX_CANDIDATE_KEYS:
                logger.warning(
                    "[github-link] hit the %s candidate-key cap; some references in this "
                    "payload were not checked",
                    _MAX_CANDIDATE_KEYS,
                )
                return found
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

    row = _find_or_create(db, repo_full_name, pr_number)

    # Staleness guard. GitHub delivers webhooks in parallel, so a PR's `opened`
    # and `closed` events can be processed out of order — and without this the
    # older payload wins by writing last, flipping a merged PR back to `open`.
    # Compare GitHub's own updated_at rather than our arrival time, which says
    # nothing about the order the events actually happened in.
    incoming_updated = _parse_ts(pr.get("updated_at"))
    if row.event_updated_at is not None and (
        incoming_updated is None or incoming_updated < row.event_updated_at
    ):
        # Two stale cases, both of which must not write:
        #
        #   older stamp  — the ordinary out-of-order delivery.
        #   NO stamp     — a payload that cannot prove it is newer. This is not
        #                  hypothetical: `pull_request_review` deliveries embed
        #                  a pull_request object, and a sparse one racing in
        #                  after the real `opened` event overwrote `body` with
        #                  NULL. A payload that cannot establish recency must
        #                  never clobber one that could.
        logger.info(
            "[github-link] ignoring stale payload for %s#%s (incoming=%s, stored=%s)",
            repo_full_name,
            pr_number,
            incoming_updated,
            row.event_updated_at,
        )
        # Return the row unchanged so the caller can still link work items —
        # linking is additive and a stale payload's keys are still valid.
        return row

    head = pr.get("head") or {}
    base = pr.get("base") or {}
    author = _resolve_author(db, (pr.get("user") or {}).get("login"))

    row.event_updated_at = incoming_updated
    row.github_id = pr.get("id")
    row.title = pr.get("title")
    row.body = pr.get("body")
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


def _find_or_create(db: Session, repo_full_name: str, pr_number: int) -> GitHubPullRequest:
    """Get the PR row for `(repo, number)`, creating it if absent.

    A plain SELECT-then-INSERT races: a PR's `opened` and `closed` deliveries
    are processed as independent background tasks, so both can miss on the
    SELECT and then both INSERT, and the loser hits
    `uq_github_pr_repo_number`. That is not hypothetical — it fired on the
    first live replay and left the delivery stranded.

    The INSERT therefore runs inside a SAVEPOINT. If the unique constraint
    trips, only the savepoint rolls back (the enclosing transaction, which may
    already hold the webhook-event row, survives) and the row the winner
    inserted is re-read.
    """
    existing = (
        db.query(GitHubPullRequest)
        .filter(
            GitHubPullRequest.repo_full_name == repo_full_name,
            GitHubPullRequest.pr_number == pr_number,
        )
        .first()
    )
    if existing is not None:
        return existing

    row = GitHubPullRequest(repo_full_name=repo_full_name, pr_number=pr_number)
    try:
        with db.begin_nested():
            db.add(row)
            db.flush()
    except IntegrityError:
        logger.info(
            "[github-link] %s#%s was created concurrently; using the existing row",
            repo_full_name,
            pr_number,
        )
        winner = (
            db.query(GitHubPullRequest)
            .filter(
                GitHubPullRequest.repo_full_name == repo_full_name,
                GitHubPullRequest.pr_number == pr_number,
            )
            .first()
        )
        if winner is None:
            # The constraint tripped but nothing is visible — a genuinely
            # unexpected state worth surfacing rather than papering over.
            raise
        return winner
    return row


def sync_links(db: Session, row: GitHubPullRequest) -> list[WorkItem]:
    """Recompute which work items this PR references and attach them.

    Scans the branch name, the title, AND the description. The description
    matters most in practice — "Fixes PROJ-12" in a PR body is how people
    actually reference tickets, and matching only branch and title missed it
    entirely.

    The cost of scanning prose is more false candidates (a body that merely
    mentions another ticket in passing). The database filter rejects anything
    that is not a real key, but it cannot tell a deliberate reference from an
    incidental mention — and because links are additive with no unlink path
    yet, a wrong link is sticky. That is the tradeoff.

    Links are additive: a key removed from a PR title later does not unlink,
    because the branch that produced the work is still the branch that
    produced the work. Unlinking is an explicit user action, not a side
    effect of an edit.
    """
    candidates = extract_candidate_keys(row.head_ref, row.title, row.body)
    matched = resolve_work_items(db, candidates)

    for work_item in matched:
        _link(db, row.id, work_item.id)

    # The relationship collection was loaded before these direct inserts, so it
    # does not reflect them (nor any link a concurrent delivery just added).
    # Expire it so callers like apply_merge_transition see the real set.
    db.expire(row, ["work_items"])
    return matched


def _link(db: Session, pull_request_id: int, work_item_id: int) -> bool:
    """Attach a work item to a PR. Returns False if the link already existed.

    Inserts into the association table directly rather than appending to the
    relationship collection, and does it inside a SAVEPOINT. The collection is
    loaded per-session, so a link added by a concurrent delivery is invisible to
    the membership check — two deliveries for the same PR then both insert and
    the loser violates `work_item_github_prs_pkey`. Observed live: it killed the
    `closed` delivery, which meant the merge transition never ran.

    Letting the constraint arbitrate is correct here: "already linked" is the
    desired end state either way, so a duplicate is success, not an error.
    """
    try:
        with db.begin_nested():
            db.execute(
                work_item_github_prs.insert().values(
                    work_item_id=work_item_id, pull_request_id=pull_request_id
                )
            )
        return True
    except IntegrityError:
        return False


def _already_announced(db: Session, work_item: WorkItem, row: GitHubPullRequest) -> bool:
    """True when this PR's merge was already logged against this work item.

    The status check alone is not enough under concurrency: two deliveries can
    both read `in_progress`, both write the target, and both log — producing
    duplicate feed entries for one merge. This makes the announcement
    idempotent on the data rather than on the read-modify-write timing, which
    also survives a delivery replay days later.
    """
    return (
        db.query(ActivityLog.id)
        .filter(
            ActivityLog.entity_type == "work_item",
            ActivityLog.entity_id == work_item.id,
            ActivityLog.action == "github_pr_merged",
            ActivityLog.details["pr_number"].as_integer() == row.pr_number,
            ActivityLog.details["repo"].as_string() == row.repo_full_name,
        )
        .first()
        is not None
    )


def apply_merge_transition(db: Session, row: GitHubPullRequest) -> list[WorkItem]:
    """Move linked work items forward when their PR merged.

    Returns the items actually transitioned. Skips anything already in a
    terminal status, anything already at the target, and anything whose merge
    has already been announced — and skips entirely when transitions are
    disabled.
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
        if _already_announced(db, work_item, row):
            logger.info(
                "[github-link] %s#%s merge already applied to %s; skipping",
                row.repo_full_name,
                row.pr_number,
                work_item.key,
            )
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
