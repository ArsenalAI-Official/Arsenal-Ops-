"""QB Time flavor of the sync worker (`_run_inside_lock_qbtime`) and the
destination switch in `run_workforce_sync`.

Reuses the domain-object helpers from `test_workforce_sync` (they only
need a Session). The QB Time client functions and `decrypt` are mocked
at their import site in `services.workforce_sync`; the QBO client's
`post_time_activity` is patched to EXPLODE, which is the point — a run
in QB Time mode must never touch the QBO write path.
"""

from __future__ import annotations

import os
import sys
from typing import Any

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import models  # noqa: F401 — registers tables with Base.metadata
from database import Base
from services.workforce_qbtime_client import (
    QBTimeApiError,
    QBTimeAuthError,
    QBTimeRateLimitError,
    TimesheetResult,
)
from services.workforce_sync import run_workforce_sync
from tests.test_workforce_sync import (
    SAT,
    _make_dev,
    _make_integration,
    _make_project,
    _make_te,
    _make_wi,
)

TEST_DB_URL = "sqlite:///:memory:"
engine = create_engine(TEST_DB_URL, connect_args={"check_same_thread": False})
TestSession = sessionmaker(autocommit=False, autoflush=False, bind=engine)


@pytest.fixture(autouse=True)
def setup_db():
    Base.metadata.create_all(bind=engine)
    yield
    Base.metadata.drop_all(bind=engine)


@pytest.fixture
def db():
    s = TestSession()
    try:
        yield s
    finally:
        s.close()


def _make_qbtime_integration(db):
    """Connected QBO row WITH a QB Time token — flips the run into QB Time
    mode. The ciphertext is a placeholder; `decrypt` is patched below."""
    integration = _make_integration(db)
    integration.qbtime_token_ciphertext = "ciphertext-qbtime"
    integration.qbtime_account_label = "Admin (admin@arsenal.test)"
    db.commit()
    return integration


@pytest.fixture
def qbtime_doubles(monkeypatch):
    """Patch the QB Time client + decrypt at the sync worker's import site.

    `state` knobs:
      - users / jobcodes: the discovery maps
      - create_calls: list of the batches handed to create_timesheets
      - create_outcomes: None → all ok with incrementing ids; a list →
        one item per CALL, each either an exception (raised) or a list
        of TimesheetResult (returned).
    """
    state: dict[str, Any] = {
        "users": {"alice@arsenal.test": 101, "bob@arsenal.test": 102},
        "jobcodes": {"acme co": 900},
        "users_raises": None,
        "jobcodes_raises": None,
        "create_calls": [],
        "create_outcomes": None,
    }
    next_id = {"n": 5000}

    def fake_users(token):
        if state["users_raises"]:
            raise state["users_raises"]
        return dict(state["users"])

    def fake_jobcodes(token):
        if state["jobcodes_raises"]:
            raise state["jobcodes_raises"]
        return dict(state["jobcodes"])

    def fake_create(token, sheets):
        state["create_calls"].append(list(sheets))
        if state["create_outcomes"] is not None:
            outcome = state["create_outcomes"].pop(0)
            if isinstance(outcome, Exception):
                raise outcome
            return outcome
        results = []
        for _ in sheets:
            next_id["n"] += 1
            results.append(
                TimesheetResult(ok=True, timesheet_id=next_id["n"], status_code=200, message="")
            )
        return results

    def qbo_write_forbidden(*args, **kwargs):
        raise AssertionError("QBO post_time_activity must never run in QB Time mode")

    monkeypatch.setattr("services.workforce_sync.decrypt", lambda ciphertext: "qbtime-token")
    monkeypatch.setattr("services.workforce_sync.fetch_qbtime_users", fake_users)
    monkeypatch.setattr("services.workforce_sync.fetch_qbtime_jobcodes", fake_jobcodes)
    monkeypatch.setattr("services.workforce_sync.create_timesheets", fake_create)
    monkeypatch.setattr("services.workforce_sync.post_time_activity", qbo_write_forbidden)
    return state


def _seed_week(db, *, hours=(4, 3)):
    """Project linked to 'Acme Co' + Alice + one entry per `hours` value."""
    project = _make_project(db)
    dev = _make_dev(db)
    wi = _make_wi(db, project.id, dev.id)
    return [_make_te(db, wi, dev.id, hours=h) for h in hours], dev, project


def test_happy_path_pushes_batched_timesheets_and_never_touches_qbo(db, qbtime_doubles):
    entries, _dev, _project = _seed_week(db)
    _make_qbtime_integration(db)

    result = run_workforce_sync(db, today=SAT)

    assert result["status"] == "ok"
    assert result["synced"] == 2
    assert result["failed"] == 0

    # One batched call, manual-timesheet fields mapped from the entries.
    assert len(qbtime_doubles["create_calls"]) == 1
    batch = qbtime_doubles["create_calls"][0]
    assert [s.user_id for s in batch] == [101, 101]
    assert {s.jobcode_id for s in batch} == {900}
    assert [s.duration_seconds for s in batch] == [4 * 3600, 3 * 3600]

    for entry in entries:
        db.refresh(entry)
        assert entry.qbtime_timesheet_id is not None
        assert entry.workforce_entry_id is None
        assert entry.submitted_at is not None


def test_without_token_runs_qbo_mode(db, monkeypatch):
    """No QB Time token → the run takes the QBO path (destination switch)."""
    _seed_week(db)
    _make_integration(db)

    qbo_calls = []

    def fake_post(db_, integration, **kwargs):
        qbo_calls.append(kwargs)
        return f"QB-{len(qbo_calls)}"

    monkeypatch.setattr("services.workforce_sync.fetch_qb_classes", lambda db_, i: {})
    monkeypatch.setattr(
        "services.workforce_sync.fetch_qb_employees",
        lambda db_, i: {"alice@arsenal.test": "EMP-1"},
    )
    monkeypatch.setattr("services.workforce_sync.post_time_activity", fake_post)
    monkeypatch.setattr(
        "services.workforce_sync.fetch_qbtime_users",
        lambda token: pytest.fail("QB Time client must not run in QBO mode"),
    )

    result = run_workforce_sync(db, today=SAT)
    assert result["status"] == "ok"
    assert len(qbo_calls) == 2


def test_entry_already_synced_to_qbo_is_not_repushed_to_qbtime(db, qbtime_doubles):
    """The no-dual-write guard: a QBO-synced entry stays put after the
    switch — QB Time's export would otherwise double it in the books."""
    entries, _dev, _project = _seed_week(db)
    entries[0].workforce_entry_id = "QB-OLD-1"
    db.commit()
    _make_qbtime_integration(db)

    result = run_workforce_sync(db, today=SAT)

    assert result["synced"] == 1
    assert len(qbtime_doubles["create_calls"]) == 1
    assert len(qbtime_doubles["create_calls"][0]) == 1
    db.refresh(entries[0])
    assert entries[0].qbtime_timesheet_id is None


def test_entry_already_synced_to_qbtime_is_not_repushed(db, qbtime_doubles):
    entries, _dev, _project = _seed_week(db, hours=(4,))
    entries[0].qbtime_timesheet_id = 777
    db.commit()
    _make_qbtime_integration(db)

    result = run_workforce_sync(db, today=SAT)

    assert result["status"] == "no_eligible"
    assert qbtime_doubles["create_calls"] == []


def test_unknown_email_is_skipped_with_reason(db, qbtime_doubles):
    _seed_week(db, hours=(2,))
    _make_qbtime_integration(db)
    qbtime_doubles["users"] = {"someone.else@arsenal.test": 999}

    result = run_workforce_sync(db, today=SAT)

    assert result["status"] == "partial"
    assert result["skipped"] == 1
    assert "no QuickBooks Time user for alice@arsenal.test" in result["reason"]


def test_missing_jobcode_is_skipped_with_reason(db, qbtime_doubles):
    _seed_week(db, hours=(2,))
    _make_qbtime_integration(db)
    qbtime_doubles["jobcodes"] = {"some other client": 1}

    result = run_workforce_sync(db, today=SAT)

    assert result["status"] == "partial"
    assert result["skipped"] == 1
    assert "no QuickBooks Time jobcode named 'Acme Co'" in result["reason"]


def test_per_item_rejection_counts_as_failure(db, qbtime_doubles):
    entries, _dev, _project = _seed_week(db)
    _make_qbtime_integration(db)
    qbtime_doubles["create_outcomes"] = [
        [
            TimesheetResult(ok=True, timesheet_id=1, status_code=200, message=""),
            TimesheetResult(
                ok=False,
                timesheet_id=None,
                status_code=417,
                message="Expectation Failed: user_id is not allowed to track time",
            ),
        ]
    ]

    result = run_workforce_sync(db, today=SAT)

    assert result["status"] == "partial"
    assert result["synced"] == 1
    assert result["failed"] == 1
    assert "not allowed to track time" in result["reason"]
    db.refresh(entries[1])
    assert entries[1].qbtime_timesheet_id is None  # retried next run


def test_rate_limit_mid_run_keeps_progress_and_reports_partial(db, qbtime_doubles, monkeypatch):
    # Chunk size 1 → two chunks for two entries; the second hits the limit.
    monkeypatch.setattr("services.workforce_sync.MAX_TIMESHEETS_PER_BATCH", 1)
    entries, _dev, _project = _seed_week(db)
    _make_qbtime_integration(db)
    qbtime_doubles["create_outcomes"] = [
        [TimesheetResult(ok=True, timesheet_id=42, status_code=200, message="")],
        QBTimeRateLimitError("QuickBooks Time rate limit hit (300 calls / 5 min).", 429),
    ]

    result = run_workforce_sync(db, today=SAT)

    assert result["status"] == "partial"
    assert result["synced"] == 1
    assert result["failed"] == 0  # untried remainder is not a failure
    assert "rate limit" in result["reason"]
    db.refresh(entries[0])
    assert entries[0].qbtime_timesheet_id == 42
    db.refresh(entries[1])
    assert entries[1].qbtime_timesheet_id is None


def test_auth_failure_mid_run_stops_with_repaste_guidance(db, qbtime_doubles, monkeypatch):
    monkeypatch.setattr("services.workforce_sync.MAX_TIMESHEETS_PER_BATCH", 1)
    _seed_week(db)
    integration = _make_qbtime_integration(db)
    qbtime_doubles["create_outcomes"] = [
        [TimesheetResult(ok=True, timesheet_id=42, status_code=200, message="")],
        QBTimeAuthError("rejected", 401),
    ]

    result = run_workforce_sync(db, today=SAT)

    assert result["status"] == "error"
    assert result["synced"] == 1
    assert "re-paste" in result["reason"]
    db.refresh(integration)
    assert integration.last_sync_status == "error"


def test_discovery_failure_is_a_clean_error(db, qbtime_doubles):
    _seed_week(db)
    _make_qbtime_integration(db)
    qbtime_doubles["users_raises"] = QBTimeApiError("boom", 500)

    result = run_workforce_sync(db, today=SAT)

    assert result["status"] == "error"
    assert "user list from QuickBooks Time" in result["reason"]
    assert qbtime_doubles["create_calls"] == []


def test_batch_level_api_error_fails_chunk_and_continues(db, qbtime_doubles, monkeypatch):
    monkeypatch.setattr("services.workforce_sync.MAX_TIMESHEETS_PER_BATCH", 1)
    entries, _dev, _project = _seed_week(db)
    _make_qbtime_integration(db)
    qbtime_doubles["create_outcomes"] = [
        QBTimeApiError("upstream 502", 502),
        [TimesheetResult(ok=True, timesheet_id=43, status_code=200, message="")],
    ]

    result = run_workforce_sync(db, today=SAT)

    assert result["status"] == "partial"
    assert result["synced"] == 1
    assert result["failed"] == 1
    db.refresh(entries[1])
    assert entries[1].qbtime_timesheet_id == 43
