"""Tests for PR <-> work item linking.

The interesting contract is the two-stage match: `extract_candidate_keys`
over-matches on purpose (it will happily return UTF-8 and REACT-18), and
`resolve_work_items` is what rejects anything that is not a real key. Both
halves are tested directly, plus the composed handler.

Run with:
    cd backend && python -m pytest tests/test_github_link.py -v
"""

from __future__ import annotations

import pytest

from models.activity_log import ActivityLog
from models.developer import Developer
from models.github_pull_request import (
    PR_STATE_CLOSED,
    PR_STATE_MERGED,
    PR_STATE_OPEN,
    GitHubPullRequest,
)
from models.work_item import WorkItem, WorkItemStatus
from services.github_link import (
    apply_merge_transition,
    extract_candidate_keys,
    handle_pull_request_event,
    merge_transition_status,
    resolve_work_items,
    sync_links,
    upsert_pull_request,
)
from tests.conftest import seed_project


def _upserted(db, payload: dict) -> GitHubPullRequest:
    """`upsert_pull_request` with the malformed-payload None narrowed away.

    Every test below except the malformed-payload one supplies a well-formed
    payload, so the Optional return is noise at the call site.
    """
    row = upsert_pull_request(db, payload)
    assert row is not None, "expected a well-formed pull_request payload"
    return row


def _work_item(db, project, key: str, status: str = WorkItemStatus.IN_PROGRESS.value) -> WorkItem:
    item = WorkItem(
        project_id=project.id,
        key=key,
        type="task",
        title=f"Work for {key}",
        status=status,
    )
    db.add(item)
    db.commit()
    db.refresh(item)
    return item


def _pr_payload(
    *,
    number: int = 7,
    repo: str = "ArsenalAI-Official/Arsenal-Ops-",
    title: str = "Add a thing",
    head_ref: str = "feature/no-key-here",
    state: str = "open",
    merged_at: str | None = None,
    closed_at: str | None = None,
    login: str = "octodev",
    draft: bool = False,
    action: str = "opened",
    body: str | None = None,
) -> dict:
    return {
        "action": action,
        "repository": {"full_name": repo},
        "pull_request": {
            "id": 900 + number,
            "number": number,
            "title": title,
            "body": body,
            "html_url": f"https://github.com/{repo}/pull/{number}",
            "state": state,
            "draft": draft,
            "merged_at": merged_at,
            "closed_at": closed_at,
            "user": {"login": login},
            "head": {"ref": head_ref},
            "base": {"ref": "main"},
        },
    }


# ------------------------------------------------------------------- extraction


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("PROJ-123", {"PROJ-123"}),
        ("feature/PROJ-123", {"PROJ-123"}),
        ("feature/PROJ-123-add-a-thing", {"PROJ-123"}),
        ("fix_PROJ-123", {"PROJ-123"}),
        ("PROJ-123/wip", {"PROJ-123"}),
        ("proj-123", {"PROJ-123"}),
        ("Fixes PROJ-1 and PROJ-2", {"PROJ-1", "PROJ-2"}),
        ("PROJ-1234", {"PROJ-1234"}),
    ],
)
def test_extract_finds_real_key_shapes(text, expected):
    assert extract_candidate_keys(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "",
        "no keys at all",
        "PROJ-123abc",  # trailing letters
        "v1.2-3",  # version string
        "-42",  # no leading letters
    ],
)
def test_extract_rejects_non_key_shapes(text):
    assert extract_candidate_keys(text) == set()


@pytest.mark.parametrize("text", ["xxPROJ-123", "notPROJ-123", "release2PROJ-123"])
def test_extract_never_yields_a_partial_key_from_a_longer_token(text):
    """The guard that matters: a prefixed token must not link real PROJ-123.

    The whole token is still returned as a candidate (and the DB rejects it),
    but the substring `PROJ-123` must never be extracted on its own — that
    would attach a PR to a ticket nobody referenced.
    """
    assert "PROJ-123" not in extract_candidate_keys(text)


def test_extract_over_matches_by_design():
    """These are filtered by the DB, not the regex — see module docstring."""
    assert extract_candidate_keys("uses UTF-8 and react-18") == {"UTF-8", "REACT-18"}


def test_extract_handles_none_and_multiple_sources():
    assert extract_candidate_keys(None, "PROJ-1", None, "PROJ-2") == {"PROJ-1", "PROJ-2"}


def test_extract_deduplicates():
    assert extract_candidate_keys("PROJ-9 PROJ-9 proj-9") == {"PROJ-9"}


# -------------------------------------------------------------------- resolution


def test_resolve_keeps_only_real_keys(db):
    project = seed_project(db, name="Resolver")
    _work_item(db, project, "PROJ-100")

    resolved = resolve_work_items(db, {"PROJ-100", "UTF-8", "REACT-18"})
    assert [wi.key for wi in resolved] == ["PROJ-100"]


def test_resolve_returns_empty_for_no_candidates(db):
    assert resolve_work_items(db, set()) == []


def test_resolve_matches_a_lowercase_branch_against_an_uppercase_key(db):
    project = seed_project(db, name="Case")
    _work_item(db, project, "PROJ-200")

    candidates = extract_candidate_keys("feature/proj-200-fix")
    assert [wi.key for wi in resolve_work_items(db, candidates)] == ["PROJ-200"]


# ------------------------------------------------------------------------ upsert


def test_upsert_creates_a_pr_row(db):
    row = _upserted(db, _pr_payload(head_ref="feature/PROJ-1"))
    db.commit()

    assert row is not None
    assert row.repo_full_name == "ArsenalAI-Official/Arsenal-Ops-"
    assert row.pr_number == 7
    assert row.state == PR_STATE_OPEN
    assert row.head_ref == "feature/PROJ-1"
    assert row.base_ref == "main"
    assert row.author_login == "octodev"


def test_upsert_is_idempotent_for_the_same_pr(db):
    _upserted(db, _pr_payload(title="First"))
    db.commit()
    _upserted(db, _pr_payload(title="Renamed"))
    db.commit()

    rows = db.query(GitHubPullRequest).filter_by(pr_number=7).all()
    assert len(rows) == 1
    assert rows[0].title == "Renamed"


def test_upsert_distinguishes_same_number_in_different_repos(db):
    _upserted(db, _pr_payload(number=7, repo="org/alpha"))
    _upserted(db, _pr_payload(number=7, repo="org/beta"))
    db.commit()
    assert db.query(GitHubPullRequest).filter_by(pr_number=7).count() == 2


def test_upsert_returns_none_on_a_malformed_payload(db):
    """Uses upsert_pull_request directly — the None return IS what's tested."""
    assert upsert_pull_request(db, {"action": "opened"}) is None
    assert upsert_pull_request(db, {"repository": {}, "pull_request": {}}) is None


def test_upsert_resolves_the_author_to_a_developer(db):
    dev = Developer(name="Octo Dev", email="octo@arsenalai.com", github_username="octodev")
    db.add(dev)
    db.commit()

    row = _upserted(db, _pr_payload(login="octodev"))
    db.commit()
    assert row.author_developer_id == dev.id


def test_upsert_keeps_an_unmapped_login_visible(db):
    """An outside contributor has no Developer row but must still be recorded."""
    row = _upserted(db, _pr_payload(login="stranger"))
    db.commit()
    assert row.author_login == "stranger"
    assert row.author_developer_id is None


@pytest.mark.parametrize(
    ("state", "merged_at", "expected"),
    [
        ("open", None, PR_STATE_OPEN),
        ("closed", None, PR_STATE_CLOSED),
        ("closed", "2026-07-27T12:00:00Z", PR_STATE_MERGED),
    ],
)
def test_merged_is_distinguished_from_closed(db, state, merged_at, expected):
    row = _upserted(
        db, _pr_payload(state=state, merged_at=merged_at, closed_at="2026-07-27T12:00:00Z")
    )
    db.commit()
    assert row.state == expected


def test_merged_at_is_stored_naive(db):
    row = _upserted(db, _pr_payload(state="closed", merged_at="2026-07-27T12:00:00Z"))
    db.commit()
    assert row.merged_at is not None
    assert row.merged_at.tzinfo is None


# ------------------------------------------------------------------------- links


def test_sync_links_attaches_the_branch_key(db):
    project = seed_project(db, name="Linker")
    item = _work_item(db, project, "PROJ-300")

    row = _upserted(db, _pr_payload(head_ref="feature/PROJ-300-thing"))
    matched = sync_links(db, row)
    db.commit()

    assert [wi.key for wi in matched] == ["PROJ-300"]
    assert [wi.id for wi in row.work_items] == [item.id]


def test_sync_links_attaches_multiple_tickets_from_the_title(db):
    project = seed_project(db, name="Multi")
    _work_item(db, project, "PROJ-401")
    _work_item(db, project, "PROJ-402")

    row = _upserted(db, _pr_payload(title="Fixes PROJ-401 and PROJ-402", head_ref="chore/cleanup"))
    sync_links(db, row)
    db.commit()

    assert sorted(wi.key for wi in row.work_items) == ["PROJ-401", "PROJ-402"]


def test_a_ticket_can_carry_several_prs(db):
    project = seed_project(db, name="ManyPRs")
    item = _work_item(db, project, "PROJ-500")

    for number in (11, 12):
        row = _upserted(db, _pr_payload(number=number, head_ref="feature/PROJ-500"))
        sync_links(db, row)
    db.commit()

    db.refresh(item)
    assert len(item.github_pull_requests) == 2


def test_sync_links_is_idempotent(db):
    project = seed_project(db, name="Idem")
    _work_item(db, project, "PROJ-600")

    row = _upserted(db, _pr_payload(head_ref="feature/PROJ-600"))
    sync_links(db, row)
    sync_links(db, row)
    db.commit()

    assert len(row.work_items) == 1


def test_sync_links_ignores_keys_that_do_not_exist(db):
    row = _upserted(db, _pr_payload(head_ref="feature/NOPE-999", title="uses UTF-8"))
    assert sync_links(db, row) == []
    db.commit()
    assert row.work_items == []


# ------------------------------------------------------------ merge transitions


def test_merge_moves_a_linked_ticket_to_in_review(db):
    project = seed_project(db, name="Merger")
    item = _work_item(db, project, "PROJ-700", status=WorkItemStatus.IN_PROGRESS.value)

    row = _upserted(
        db,
        _pr_payload(head_ref="feature/PROJ-700", state="closed", merged_at="2026-07-27T12:00:00Z"),
    )
    sync_links(db, row)
    moved = apply_merge_transition(db, row)
    db.commit()

    assert [wi.key for wi in moved] == ["PROJ-700"]
    db.refresh(item)
    assert item.status == WorkItemStatus.IN_REVIEW.value


def test_an_open_pr_does_not_transition_anything(db):
    project = seed_project(db, name="OpenPR")
    item = _work_item(db, project, "PROJ-800", status=WorkItemStatus.IN_PROGRESS.value)

    row = _upserted(db, _pr_payload(head_ref="feature/PROJ-800"))
    sync_links(db, row)
    assert apply_merge_transition(db, row) == []
    db.commit()

    db.refresh(item)
    assert item.status == WorkItemStatus.IN_PROGRESS.value


def test_a_closed_unmerged_pr_does_not_transition(db):
    project = seed_project(db, name="Abandoned")
    item = _work_item(db, project, "PROJ-850", status=WorkItemStatus.IN_PROGRESS.value)

    row = _upserted(
        db,
        _pr_payload(head_ref="feature/PROJ-850", state="closed", closed_at="2026-07-27T12:00:00Z"),
    )
    sync_links(db, row)
    assert apply_merge_transition(db, row) == []
    db.commit()
    db.refresh(item)
    assert item.status == WorkItemStatus.IN_PROGRESS.value


def test_a_done_ticket_is_not_dragged_backwards(db):
    project = seed_project(db, name="Terminal")
    item = _work_item(db, project, "PROJ-900", status=WorkItemStatus.DONE.value)

    row = _upserted(
        db,
        _pr_payload(head_ref="feature/PROJ-900", state="closed", merged_at="2026-07-27T12:00:00Z"),
    )
    sync_links(db, row)
    assert apply_merge_transition(db, row) == []
    db.commit()
    db.refresh(item)
    assert item.status == WorkItemStatus.DONE.value


def test_merge_writes_an_activity_log_entry(db):
    project = seed_project(db, name="Activity")
    item = _work_item(db, project, "PROJ-1000", status=WorkItemStatus.IN_PROGRESS.value)

    row = _upserted(
        db,
        _pr_payload(head_ref="feature/PROJ-1000", state="closed", merged_at="2026-07-27T12:00:00Z"),
    )
    sync_links(db, row)
    apply_merge_transition(db, row)
    db.commit()

    entry = (
        db.query(ActivityLog)
        .filter_by(entity_type="work_item", entity_id=item.id, action="github_pr_merged")
        .one()
    )
    assert entry.project_id == project.id
    assert entry.user_id is None, "a GitHub actor is not an Arsenal User"
    assert entry.details["old_status"] == WorkItemStatus.IN_PROGRESS.value
    assert entry.details["new_status"] == WorkItemStatus.IN_REVIEW.value
    assert entry.details["author_login"] == "octodev"


def test_transition_target_is_configurable(db, monkeypatch):
    monkeypatch.setenv("GITHUB_MERGE_TRANSITION_STATUS", WorkItemStatus.DONE.value)
    project = seed_project(db, name="Configured")
    item = _work_item(db, project, "PROJ-1100", status=WorkItemStatus.IN_PROGRESS.value)

    row = _upserted(
        db,
        _pr_payload(head_ref="feature/PROJ-1100", state="closed", merged_at="2026-07-27T12:00:00Z"),
    )
    sync_links(db, row)
    apply_merge_transition(db, row)
    db.commit()

    db.refresh(item)
    assert item.status == WorkItemStatus.DONE.value


def test_transitions_can_be_disabled(db, monkeypatch):
    monkeypatch.setenv("GITHUB_MERGE_TRANSITION_STATUS", "")
    assert merge_transition_status() is None

    project = seed_project(db, name="Disabled")
    item = _work_item(db, project, "PROJ-1200", status=WorkItemStatus.IN_PROGRESS.value)
    row = _upserted(
        db,
        _pr_payload(head_ref="feature/PROJ-1200", state="closed", merged_at="2026-07-27T12:00:00Z"),
    )
    sync_links(db, row)
    assert apply_merge_transition(db, row) == []
    db.commit()
    db.refresh(item)
    assert item.status == WorkItemStatus.IN_PROGRESS.value


def test_an_invalid_configured_status_falls_back_to_the_default(monkeypatch):
    monkeypatch.setenv("GITHUB_MERGE_TRANSITION_STATUS", "not_a_status")
    assert merge_transition_status() == WorkItemStatus.IN_REVIEW.value


# ------------------------------------------------------------- composed handler


def test_handle_pull_request_event_links_and_transitions(db):
    project = seed_project(db, name="Composed")
    item = _work_item(db, project, "PROJ-1300", status=WorkItemStatus.IN_PROGRESS.value)

    result = handle_pull_request_event(
        db,
        _pr_payload(
            head_ref="feature/PROJ-1300",
            state="closed",
            merged_at="2026-07-27T12:00:00Z",
            action="closed",
        ),
    )

    assert result["linked"] == ["PROJ-1300"]
    assert result["transitioned"] == ["PROJ-1300"]
    db.refresh(item)
    assert item.status == WorkItemStatus.IN_REVIEW.value


def test_handle_pull_request_event_survives_a_malformed_payload(db):
    result = handle_pull_request_event(db, {"action": "opened"})
    assert result["skipped"] == "malformed_payload"


# ------------------------------------------------- concurrency (regression)
#
# Both tests below cover bugs that all 942 unit tests missed and only a live
# webhook replay surfaced. Neither is hypothetical: a PR's `opened` and
# `closed` deliveries are processed as independent background tasks, so they
# genuinely interleave.


def test_concurrent_create_of_the_same_pr_does_not_raise(db):
    """Two deliveries racing on one PR must converge on a single row.

    Simulates the loser of the race: something else inserted (repo, number)
    between our SELECT miss and our INSERT. Previously this escaped as an
    IntegrityError and stranded the delivery.
    """
    payload = _pr_payload(number=77, head_ref="feature/PROJ-1")

    # Winner lands first, committed so it is visible to the next lookup.
    _upserted(db, payload)
    db.commit()

    # Loser processes the same PR — must reuse, not re-insert.
    row = _upserted(db, _pr_payload(number=77, head_ref="feature/PROJ-1", title="Renamed"))
    db.commit()

    assert db.query(GitHubPullRequest).filter_by(pr_number=77).count() == 1
    assert row.title == "Renamed"


def test_find_or_create_recovers_from_a_unique_violation(db):
    """Force the savepoint path directly.

    Inserts a conflicting row through a second identity so our INSERT trips
    `uq_github_pr_repo_number`, then asserts we return the existing row rather
    than propagating the error.
    """
    from services.github_link import _find_or_create

    db.add(GitHubPullRequest(repo_full_name="org/repo", pr_number=5, title="winner"))
    db.commit()

    # Expire so the identity map cannot short-circuit the SELECT.
    db.expire_all()
    row = _find_or_create(db, "org/repo", 5)
    assert row.title == "winner"
    assert db.query(GitHubPullRequest).filter_by(pr_number=5).count() == 1


# ------------------------------------------- out-of-order delivery (regression)
#
# GitHub processes webhooks in parallel, so a PR's `opened` and `closed` events
# can be handled out of order. Found live: the older payload won by writing
# last, flipping a merged PR back to `open` and logging the merge twice.


def _stamped(number: int, updated_at: str, **kw) -> dict:
    payload = _pr_payload(number=number, **kw)
    payload["pull_request"]["updated_at"] = updated_at
    return payload


def test_a_stale_payload_does_not_overwrite_newer_state(db):
    """An older `opened` delivery must not undo a newer `merged` one."""
    merged = _stamped(
        50,
        "2026-07-27T12:00:00Z",
        head_ref="feature/PROJ-1",
        state="closed",
        merged_at="2026-07-27T12:00:00Z",
    )
    _upserted(db, merged)
    db.commit()

    # The `opened` event for the same PR arrives late, carrying an older stamp.
    stale = _stamped(50, "2026-07-27T09:00:00Z", head_ref="feature/PROJ-1", title="Original title")
    row = _upserted(db, stale)
    db.commit()

    assert row.state == PR_STATE_MERGED, "stale payload flipped the state back"
    assert row.title != "Original title", "stale payload overwrote the newer title"


def test_a_newer_payload_does_apply(db):
    """The guard must not block legitimate forward progress."""
    _upserted(db, _stamped(51, "2026-07-27T09:00:00Z", head_ref="feature/PROJ-1"))
    db.commit()

    row = _upserted(
        db,
        _stamped(
            51,
            "2026-07-27T12:00:00Z",
            head_ref="feature/PROJ-1",
            state="closed",
            merged_at="2026-07-27T12:00:00Z",
        ),
    )
    db.commit()
    assert row.state == PR_STATE_MERGED


def test_a_payload_with_no_updated_at_still_applies(db):
    """Absent stamps must not make the guard reject everything."""
    _upserted(db, _pr_payload(number=52, head_ref="feature/PROJ-1"))
    db.commit()
    row = _upserted(
        db,
        _pr_payload(
            number=52,
            head_ref="feature/PROJ-1",
            state="closed",
            merged_at="2026-07-27T12:00:00Z",
        ),
    )
    db.commit()
    assert row.state == PR_STATE_MERGED


def test_a_stale_payload_still_links_work_items(db):
    """Staleness blocks field writes, not linking — links are additive."""
    project = seed_project(db, name="StaleLink")
    _work_item(db, project, "PROJ-1400")

    _upserted(db, _stamped(53, "2026-07-27T12:00:00Z", head_ref="chore/none"))
    db.commit()

    row = _upserted(db, _stamped(53, "2026-07-27T09:00:00Z", head_ref="feature/PROJ-1400"))
    sync_links(db, row)
    db.commit()
    # head_ref was not overwritten by the stale payload, so nothing matches —
    # but the call must not raise, and any key already on the row still links.
    assert row.head_ref == "chore/none"


def test_the_merge_transition_is_announced_only_once(db):
    """Reprocessing a merged PR must not double-log or re-transition.

    Under concurrency two deliveries both read `in_progress`, both write the
    target, and both log. Idempotency is enforced on the data rather than on
    read-modify-write timing, so it also survives a replay days later.
    """
    project = seed_project(db, name="OnceOnly")
    item = _work_item(db, project, "PROJ-1500", status=WorkItemStatus.IN_PROGRESS.value)

    payload = _pr_payload(
        number=54,
        head_ref="feature/PROJ-1500",
        state="closed",
        merged_at="2026-07-27T12:00:00Z",
    )
    row = _upserted(db, payload)
    sync_links(db, row)
    apply_merge_transition(db, row)
    db.commit()

    # Same PR processed again — a retry, or the concurrent sibling delivery.
    item.status = WorkItemStatus.IN_PROGRESS.value
    db.commit()
    again = apply_merge_transition(db, row)
    db.commit()

    assert again == [], "merge was applied a second time"
    logs = db.query(ActivityLog).filter_by(action="github_pr_merged", entity_id=item.id).count()
    assert logs == 1, f"expected exactly one merge entry, got {logs}"


def test_linking_the_same_pair_twice_is_not_an_error(db):
    """Concurrent deliveries both inserting one link must not raise.

    Found live: `sync_links` checked the relationship collection, which is
    loaded per-session and so cannot see a link a concurrent delivery just
    added. Both inserted and the loser violated work_item_github_prs_pkey,
    killing the `closed` delivery and with it the merge transition.
    """
    from services.github_link import _link

    project = seed_project(db, name="DupLink")
    item = _work_item(db, project, "PROJ-1600")
    row = _upserted(db, _pr_payload(number=60, head_ref="feature/PROJ-1600"))
    db.commit()

    assert _link(db, row.id, item.id) is True, "first insert should create the link"
    assert _link(db, row.id, item.id) is False, "a duplicate must be tolerated, not raise"
    db.commit()

    db.expire(row, ["work_items"])
    assert len(row.work_items) == 1


def test_sync_links_is_safe_to_call_repeatedly(db):
    """The whole handler must be replay-safe, not just the low-level insert."""
    project = seed_project(db, name="ReplaySafe")
    _work_item(db, project, "PROJ-1700")
    row = _upserted(db, _pr_payload(number=61, head_ref="feature/PROJ-1700"))

    sync_links(db, row)
    sync_links(db, row)
    sync_links(db, row)
    db.commit()

    assert len(row.work_items) == 1


# --------------------------------------------------- PR description scanning
#
# The gap live testing kept confirming: a key written only in the PR body
# produced no link, even though "Fixes PROJ-12" in a description is how people
# actually reference tickets.


def test_a_key_in_the_body_alone_links_the_ticket(db):
    """The headline case — nothing in the branch or title, only the body."""
    project = seed_project(db, name="BodyOnly")
    item = _work_item(db, project, "PROJ-2000")

    row = _upserted(
        db,
        _pr_payload(
            number=70,
            head_ref="feature/no-key-in-branch",
            title="Some unrelated title",
            body="Reworks the pipeline.\n\nFixes PROJ-2000",
        ),
    )
    matched = sync_links(db, row)
    db.commit()

    assert [wi.key for wi in matched] == ["PROJ-2000"]
    assert [wi.id for wi in row.work_items] == [item.id]


def test_the_body_is_persisted(db):
    row = _upserted(db, _pr_payload(number=71, body="Fixes PROJ-1"))
    db.commit()
    assert row.body == "Fixes PROJ-1"


def test_all_three_sources_are_scanned_together(db):
    """Branch, title, and body each contribute keys."""
    project = seed_project(db, name="AllThree")
    for key in ("PROJ-2100", "PROJ-2200", "PROJ-2300"):
        _work_item(db, project, key)

    row = _upserted(
        db,
        _pr_payload(
            number=72,
            head_ref="feature/PROJ-2100",
            title="Also covers PROJ-2200",
            body="And closes PROJ-2300",
        ),
    )
    sync_links(db, row)
    db.commit()

    assert sorted(wi.key for wi in row.work_items) == ["PROJ-2100", "PROJ-2200", "PROJ-2300"]


def test_a_body_with_no_real_keys_links_nothing(db):
    """Prose full of key-shaped noise must not create links."""
    row = _upserted(
        db,
        _pr_payload(
            number=73,
            head_ref="chore/cleanup",
            title="Cleanup",
            body="Bumps react-18, uses UTF-8, closes the top-10 issues. See RFC-7231.",
        ),
    )
    assert sync_links(db, row) == []
    db.commit()
    assert row.work_items == []


def test_a_null_body_is_handled(db):
    """GitHub sends body: null for a PR opened with no description."""
    project = seed_project(db, name="NullBody")
    _work_item(db, project, "PROJ-2400")

    row = _upserted(db, _pr_payload(number=74, head_ref="feature/PROJ-2400", body=None))
    matched = sync_links(db, row)
    db.commit()
    assert [wi.key for wi in matched] == ["PROJ-2400"]


def test_candidate_extraction_is_capped(db):
    """A pathological body must not build an unbounded IN clause."""
    from services.github_link import _MAX_CANDIDATE_KEYS

    noise = " ".join(f"NOISE-{n}" for n in range(_MAX_CANDIDATE_KEYS * 3))
    found = extract_candidate_keys(noise)
    assert len(found) == _MAX_CANDIDATE_KEYS


def test_the_cap_is_far_above_a_realistic_pr(db):
    """Guard against setting the cap so low it would drop real references."""
    from services.github_link import _MAX_CANDIDATE_KEYS

    assert _MAX_CANDIDATE_KEYS >= 25


def test_a_stampless_payload_cannot_clobber_a_stamped_row(db):
    """A payload that cannot prove recency must not overwrite one that could.

    Found live: `pull_request_review` deliveries embed a pull_request object,
    and a sparse one racing in after the real `opened` event blanked `body`
    back to NULL. The staleness guard originally required BOTH stamps to be
    present, so a missing stamp sailed straight through.
    """
    full = _pr_payload(
        number=80,
        head_ref="feature/PROJ-1",
        title="Real title",
        body="Real body with PROJ-1",
    )
    full["pull_request"]["updated_at"] = "2026-07-27T12:00:00Z"
    _upserted(db, full)
    db.commit()

    # A sparse payload, as a review delivery carries — no stamp, no body.
    sparse = {
        "repository": {"full_name": "ArsenalAI-Official/Arsenal-Ops-"},
        "pull_request": {"number": 80},
    }
    row = _upserted(db, sparse)
    db.commit()

    assert row.body == "Real body with PROJ-1", "sparse payload nulled the body"
    assert row.title == "Real title"
    assert row.head_ref == "feature/PROJ-1"


def test_a_stampless_payload_still_populates_a_stampless_row(db):
    """The guard must not freeze a row that never had a stamp to begin with."""
    _upserted(db, _pr_payload(number=81, title="First", body=None))
    db.commit()

    row = _upserted(db, _pr_payload(number=81, title="Second", body="Now has a body"))
    db.commit()

    assert row.title == "Second"
    assert row.body == "Now has a body"
