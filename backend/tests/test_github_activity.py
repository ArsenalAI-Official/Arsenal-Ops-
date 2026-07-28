"""Tests for GitHub activity ingestion and developer metrics.

The behaviours that matter most here are the ones that keep metrics honest:
commits must not inflate on a force-push or a redelivered webhook, a developer
with no GitHub username must read as "not linked" rather than as zero activity,
and reviews must be counted so the metrics do not punish reviewing.

Run with:
    cd backend && python -m pytest tests/test_github_activity.py -v
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest

from models.developer import Developer
from models.github_commit import GitHubCommit
from models.github_pull_request import GitHubPullRequest
from models.github_review import GitHubReview
from services.capacity_service import week_boundaries
from services.github_activity import (
    _branch_from_ref,
    developer_activity,
    handle_pull_request_review_event,
    handle_push_event,
    team_activity,
)
from services.github_link import upsert_pull_request
from time_utils import utcnow

REPO = "ArsenalAI-Official/Arsenal-Ops-"


def _dev(db, name: str, username: str | None, *, external: bool = False) -> Developer:
    developer = Developer(
        name=name,
        email=f"{name.lower().replace(' ', '.')}@arsenalai.com",
        github_username=username,
        is_external=external,
    )
    db.add(developer)
    db.commit()
    db.refresh(developer)
    return developer


def _in_window() -> str:
    """An ISO timestamp comfortably inside the current capacity week."""
    start, _ = week_boundaries()
    return (start + timedelta(hours=1)).isoformat() + "Z"


def _push_payload(
    *,
    shas: list[str],
    login: str | None = "octodev",
    email: str = "octo@arsenalai.com",
    ref: str = "refs/heads/main",
    timestamp: str | None = None,
) -> dict:
    return {
        "ref": ref,
        "repository": {"full_name": REPO},
        "commits": [
            {
                "id": sha,
                "message": f"Commit {sha}",
                "url": f"https://github.com/{REPO}/commit/{sha}",
                "timestamp": timestamp or _in_window(),
                "author": {"username": login, "email": email},
            }
            for sha in shas
        ],
    }


def _pr_payload(number: int = 3, login: str = "octodev", **overrides: Any) -> dict[str, Any]:
    pull_request: dict[str, Any] = {
        "id": 500 + number,
        "number": number,
        "title": "A change",
        "html_url": f"https://github.com/{REPO}/pull/{number}",
        "state": "open",
        "draft": False,
        "user": {"login": login},
        "head": {"ref": "feature/thing"},
        "base": {"ref": "main"},
    }
    pull_request.update(overrides)
    return {
        "action": "opened",
        "repository": {"full_name": REPO},
        "pull_request": pull_request,
    }


# ------------------------------------------------------------------ ref parsing


@pytest.mark.parametrize(
    ("ref", "expected"),
    [
        ("refs/heads/main", "main"),
        ("refs/heads/feature/PROJ-1", "feature/PROJ-1"),
        ("refs/tags/v1.0", None),
        (None, None),
        ("", None),
    ],
)
def test_branch_from_ref(ref, expected):
    assert _branch_from_ref(ref) == expected


# --------------------------------------------------------------- push ingestion


def test_push_ingests_commits(db):
    _dev(db, "Octo Dev", "octodev")
    result = handle_push_event(db, _push_payload(shas=["a" * 40, "b" * 40]))

    assert result["ingested"] == 2
    assert db.query(GitHubCommit).count() == 2


def test_push_resolves_the_author_by_login(db):
    developer = _dev(db, "Octo Dev", "octodev")
    handle_push_event(db, _push_payload(shas=["c" * 40]))

    commit = db.query(GitHubCommit).one()
    assert commit.author_developer_id == developer.id


def test_push_falls_back_to_email_when_no_login(db):
    """Web-UI edits and some bots send no username in the push payload."""
    developer = _dev(db, "Mail Dev", None)
    handle_push_event(db, _push_payload(shas=["d" * 40], login=None, email=developer.email))
    assert db.query(GitHubCommit).one().author_developer_id == developer.id


def test_push_keeps_an_unresolvable_author_visible(db):
    handle_push_event(
        db, _push_payload(shas=["e" * 40], login="stranger", email="stranger@example.com")
    )
    commit = db.query(GitHubCommit).one()
    assert commit.author_login == "stranger"
    assert commit.author_developer_id is None


def test_redelivered_push_does_not_double_count(db):
    """The whole point of keying on sha — metrics must not inflate on retry."""
    payload = _push_payload(shas=["f" * 40, "0" * 40])
    handle_push_event(db, payload)
    second = handle_push_event(db, payload)

    assert second["ingested"] == 0
    assert db.query(GitHubCommit).count() == 2


def test_a_commit_landing_on_a_new_branch_updates_the_branch(db):
    sha = "1" * 40
    handle_push_event(db, _push_payload(shas=[sha], ref="refs/heads/feature/x"))
    assert db.query(GitHubCommit).one().branch == "feature/x"

    handle_push_event(db, _push_payload(shas=[sha], ref="refs/heads/main"))
    assert db.query(GitHubCommit).one().branch == "main"
    assert db.query(GitHubCommit).count() == 1


def test_push_with_no_commits_is_a_noop(db):
    """Branch-delete pushes carry an empty commit list."""
    result = handle_push_event(db, _push_payload(shas=[]))
    assert result["ingested"] == 0
    assert db.query(GitHubCommit).count() == 0


def test_push_without_a_repository_is_skipped(db):
    assert handle_push_event(db, {"ref": "refs/heads/main"})["skipped"] == "malformed_payload"


def test_push_skips_commits_with_no_sha(db):
    payload = _push_payload(shas=["2" * 40])
    payload["commits"].append({"message": "no id", "author": {}})
    assert handle_push_event(db, payload)["ingested"] == 1


# ------------------------------------------------------------- review ingestion


def _review_payload(review_id: int = 4001, login: str = "reviewer1", state: str = "APPROVED"):
    return {
        "action": "submitted",
        "repository": {"full_name": REPO},
        "pull_request": {"number": 3},
        "review": {
            "id": review_id,
            "state": state,
            "html_url": f"https://github.com/{REPO}/pull/3#r{review_id}",
            "submitted_at": _in_window(),
            "user": {"login": login},
        },
    }


def test_review_is_ingested_and_linked_to_its_pr(db):
    _dev(db, "Reviewer One", "reviewer1")
    upsert_pull_request(db, _pr_payload(number=3))
    db.commit()

    result = handle_pull_request_review_event(db, _review_payload())
    assert result["ingested"] == 1

    review = db.query(GitHubReview).one()
    assert review.state == "approved"
    assert review.reviewer_login == "reviewer1"
    assert review.reviewer_developer_id is not None


def test_review_for_an_unknown_pr_creates_the_pr_row(db):
    """A review must never be dropped just because its PR row is missing.

    Reviews and pull_request deliveries are processed concurrently, so a review
    can genuinely arrive first — and a webhook enabled mid-flight misses the
    `opened` event entirely. GitHub includes the full pull_request object on
    review events, so the row is created from it rather than losing the signal.
    """
    payload = _review_payload()
    payload["pull_request"] = _pr_payload(number=3)["pull_request"]

    result = handle_pull_request_review_event(db, payload)

    assert result["ingested"] == 1
    assert db.query(GitHubReview).count() == 1
    assert db.query(GitHubPullRequest).filter_by(pr_number=3).count() == 1


def test_review_with_no_usable_pull_request_is_skipped(db):
    """A payload carrying no repo/number is genuinely unusable — skip it."""
    payload = _review_payload()
    payload.pop("repository")
    payload["pull_request"] = {}

    result = handle_pull_request_review_event(db, payload)
    assert result["skipped"] == "unknown_pull_request"
    assert db.query(GitHubReview).count() == 0


def test_redelivered_review_does_not_double_count(db):
    _dev(db, "Reviewer One", "reviewer1")
    upsert_pull_request(db, _pr_payload(number=3))
    db.commit()

    handle_pull_request_review_event(db, _review_payload())
    handle_pull_request_review_event(db, _review_payload())
    assert db.query(GitHubReview).count() == 1


def test_a_dismissed_review_updates_state_rather_than_vanishing(db):
    """A dismissed review is still work that was done."""
    _dev(db, "Reviewer One", "reviewer1")
    upsert_pull_request(db, _pr_payload(number=3))
    db.commit()

    handle_pull_request_review_event(db, _review_payload(state="APPROVED"))
    handle_pull_request_review_event(db, _review_payload(state="DISMISSED"))

    assert db.query(GitHubReview).one().state == "dismissed"


def test_malformed_review_payload_is_skipped(db):
    assert handle_pull_request_review_event(db, {"action": "submitted"})["ingested"] == 0


# ------------------------------------------------------------------- aggregation


def test_developer_activity_counts_all_four_signals(db):
    developer = _dev(db, "Octo Dev", "octodev")
    handle_push_event(db, _push_payload(shas=["3" * 40, "4" * 40]))

    upsert_pull_request(db, _pr_payload(number=10))
    upsert_pull_request(
        db,
        _pr_payload(number=11, state="closed", merged_at=_in_window()),
    )
    db.commit()
    handle_pull_request_review_event(db, _review_payload(review_id=9001, login="octodev"))

    stats = developer_activity(db, developer.id)
    assert stats["commits"] == 2
    assert stats["prs_opened"] == 2
    assert stats["prs_merged"] == 1
    # The review targeted PR #3, which had no row — the handler now creates it
    # from the review payload rather than dropping the review, so it counts.
    assert stats["reviews_given"] == 1


def test_activity_excludes_work_outside_the_window(db):
    developer = _dev(db, "Octo Dev", "octodev")
    start, _ = week_boundaries()
    long_ago = (start - timedelta(days=30)).isoformat() + "Z"
    handle_push_event(db, _push_payload(shas=["5" * 40], timestamp=long_ago))

    assert developer_activity(db, developer.id)["commits"] == 0


def test_activity_respects_an_explicit_window(db):
    developer = _dev(db, "Octo Dev", "octodev")
    handle_push_event(db, _push_payload(shas=["6" * 40]))

    stats = developer_activity(
        db,
        developer.id,
        window_start=utcnow() - timedelta(days=90),
        window_end=utcnow() + timedelta(days=1),
    )
    assert stats["commits"] == 1


def test_team_activity_lists_every_internal_developer(db):
    _dev(db, "Alpha Dev", "alphadev")
    _dev(db, "Beta Dev", None)

    rows = team_activity(db)
    assert {r["developer_name"] for r in rows} == {"Alpha Dev", "Beta Dev"}


def test_team_activity_flags_developers_with_no_github_username(db):
    """An unlinked developer must not read as zero activity."""
    _dev(db, "Unlinked Dev", None)
    row = next(r for r in team_activity(db) if r["developer_name"] == "Unlinked Dev")
    assert row["github_linked"] is False
    assert row["commits"] == 0


def test_team_activity_can_exclude_externals(db):
    _dev(db, "Internal Dev", "internal")
    _dev(db, "External Dev", "external", external=True)

    internal_names = {r["developer_name"] for r in team_activity(db, internal_only=True)}
    all_names = {r["developer_name"] for r in team_activity(db, internal_only=False)}

    assert "External Dev" not in internal_names
    assert "External Dev" in all_names


def test_team_activity_attributes_commits_to_the_right_developer(db):
    alpha = _dev(db, "Alpha Dev", "alphadev")
    _dev(db, "Beta Dev", "betadev")
    handle_push_event(
        db, _push_payload(shas=["7" * 40, "8" * 40], login="alphadev", email="a@arsenalai.com")
    )

    rows = {r["developer_id"]: r for r in team_activity(db)}
    assert rows[alpha.id]["commits"] == 2
    assert all(r["commits"] == 0 for did, r in rows.items() if did != alpha.id)
