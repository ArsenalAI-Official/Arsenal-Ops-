"""QB Time flavor of the per-developer Submit flow
(`timesheet_service._submit_inside_lock_qbtime`) and its destination switch.

Same doubles strategy as test_workforce_qbtime_sync: QB Time client
functions patched at the import site in `services.timesheet_service`,
token via the QBTIME_ACCESS_TOKEN env var, and the QBO write patched to
EXPLODE — a submit in QB Time mode must never post TimeActivity.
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
from services.timesheet_service import get_my_timesheet, submit_my_timesheet
from services.workforce_qbtime_client import (
    QBTimeRateLimitError,
    TimesheetResult,
)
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


@pytest.fixture
def qbtime_doubles(monkeypatch):
    """QB Time client doubles at timesheet_service's import site + env token."""
    state: dict[str, Any] = {
        "users": {"alice@arsenal.test": 101},
        "jobcodes": {"acme co": 900},
        "create_calls": [],
        "create_outcomes": None,
    }
    next_id = {"n": 7000}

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

    monkeypatch.setenv("QBTIME_ACCESS_TOKEN", "qbtime-token")
    monkeypatch.setattr(
        "services.timesheet_service.fetch_qbtime_users", lambda token: dict(state["users"])
    )
    monkeypatch.setattr(
        "services.timesheet_service.fetch_qbtime_jobcodes", lambda token: dict(state["jobcodes"])
    )
    monkeypatch.setattr("services.timesheet_service.create_timesheets", fake_create)
    monkeypatch.setattr("services.timesheet_service.post_time_activity", qbo_write_forbidden)
    return state


def _seed(db, *, hours=(4, 3)):
    project = _make_project(db)
    dev = _make_dev(db)
    wi = _make_wi(db, project.id, dev.id)
    entries = [_make_te(db, wi, dev.id, hours=h) for h in hours]
    _make_integration(db)
    return entries, dev, project


def test_submit_pushes_qbtime_timesheets_and_never_touches_qbo(db, qbtime_doubles):
    entries, dev, _project = _seed(db)

    result = submit_my_timesheet(db, dev, today=SAT)

    assert result["status"] == "ok"
    assert result["submitted_count"] == 2
    assert result["synced_count"] == 2
    assert result["failed"] == []

    assert len(qbtime_doubles["create_calls"]) == 1
    batch = qbtime_doubles["create_calls"][0]
    assert [s.user_id for s in batch] == [101, 101]
    assert [s.duration_seconds for s in batch] == [4 * 3600, 3 * 3600]

    for entry in entries:
        db.refresh(entry)
        assert entry.qbtime_timesheet_id is not None
        assert entry.workforce_entry_id is None
        assert entry.submitted_at is not None


def test_get_my_timesheet_counts_qbtime_synced_as_synced(db, qbtime_doubles):
    _entries, dev, _project = _seed(db, hours=(2,))
    submit_my_timesheet(db, dev, today=SAT)

    sheet = get_my_timesheet(db, dev, today=SAT)
    entry_row = sheet["clients"][0]["projects"][0]["entries"][0]
    assert entry_row["synced"] is True
    assert sheet["syncable_unsubmitted_count"] == 0

    # Second submit finds nothing eligible.
    again = submit_my_timesheet(db, dev, today=SAT)
    assert again["status"] == "ok"
    assert again["submitted_count"] == 0
    assert len(qbtime_doubles["create_calls"]) == 1


def test_unknown_dev_email_is_a_clean_error(db, qbtime_doubles):
    _entries, dev, _project = _seed(db, hours=(2,))
    qbtime_doubles["users"] = {"someone.else@arsenal.test": 999}

    result = submit_my_timesheet(db, dev, today=SAT)

    assert result["status"] == "error"
    assert "No QuickBooks Time user matches" in result["reason"]
    assert qbtime_doubles["create_calls"] == []


def test_missing_jobcode_is_a_per_entry_failure_and_retryable(db, qbtime_doubles):
    entries, dev, _project = _seed(db, hours=(2,))
    qbtime_doubles["jobcodes"] = {"some other client": 1}

    result = submit_my_timesheet(db, dev, today=SAT)

    assert result["status"] == "partial"
    assert result["synced_count"] == 0
    assert len(result["failed"]) == 1
    assert "No QuickBooks Time jobcode" in result["failed"][0]["error"]
    db.refresh(entries[0])
    assert entries[0].qbtime_timesheet_id is None
    assert entries[0].submitted_at is not None  # submitted-not-synced → next click retries


def test_qbo_synced_entry_is_not_resubmitted_to_qbtime(db, qbtime_doubles):
    entries, dev, _project = _seed(db, hours=(2,))
    entries[0].workforce_entry_id = "QB-OLD-1"
    db.commit()

    result = submit_my_timesheet(db, dev, today=SAT)

    assert result["submitted_count"] == 0
    assert qbtime_doubles["create_calls"] == []


def test_rate_limit_marks_remainder_failed_but_keeps_progress(db, qbtime_doubles, monkeypatch):
    monkeypatch.setattr("services.timesheet_service.MAX_TIMESHEETS_PER_BATCH", 1)
    entries, dev, _project = _seed(db)
    qbtime_doubles["create_outcomes"] = [
        [TimesheetResult(ok=True, timesheet_id=71, status_code=200, message="")],
        QBTimeRateLimitError("rate limit", 429),
    ]

    result = submit_my_timesheet(db, dev, today=SAT)

    assert result["status"] == "partial"
    assert result["synced_count"] == 1
    assert len(result["failed"]) == 1
    assert "rate-limited" in result["failed"][0]["error"]
    db.refresh(entries[0])
    assert entries[0].qbtime_timesheet_id == 71
    db.refresh(entries[1])
    assert entries[1].qbtime_timesheet_id is None


def test_without_token_submit_uses_qbo_path(db, monkeypatch):
    monkeypatch.delenv("QBTIME_ACCESS_TOKEN", raising=False)
    _entries, dev, _project = _seed(db)

    qbo_calls = []

    def fake_post(db_, integration, **kwargs):
        qbo_calls.append(kwargs)
        return f"QB-{len(qbo_calls)}"

    monkeypatch.setattr("services.timesheet_service.fetch_qb_classes", lambda db_, i: {})
    monkeypatch.setattr(
        "services.timesheet_service.fetch_qb_employees",
        lambda db_, i: {"alice@arsenal.test": "EMP-1"},
    )
    monkeypatch.setattr("services.timesheet_service.post_time_activity", fake_post)
    monkeypatch.setattr(
        "services.timesheet_service.fetch_qbtime_users",
        lambda token: pytest.fail("QB Time client must not run in QBO mode"),
    )

    result = submit_my_timesheet(db, dev, today=SAT)
    assert result["status"] == "ok"
    assert len(qbo_calls) == 2
