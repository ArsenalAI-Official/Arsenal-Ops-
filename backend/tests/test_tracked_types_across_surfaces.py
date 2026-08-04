"""Every progress/status surface counts the tracked types only.

Companion to ``test_sprint_completion_tracked_types.py``, which covers the sprint
endpoints. This one pins the remaining aggregations that used to count all seven
types, so an epic was counted beside the very children it rolls up:

  * ``GET /projects/{id}/analytics``  — distributions, velocity, burndown, totals
  * ``get_work_item_stats_batch``     — the project cards' completion_pct
  * ``GET /admin/dashboard/stats``    — tickets_by_status / by_priority
  * pulse ``_derive_summary``         — deliveryPct / pointsTotal

It also pins the one deliberate asymmetry: HOURS span every non-epic type,
because a Story/Task/Bug does NOT roll up its subtasks' hours (see
``update_epic_hours``) — so excluding subtasks there would delete real logged
time, while counting epics would double-count it.
"""

import os
import sys
from datetime import datetime

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from database import Base
from models import (  # noqa: F401
    activity_log,
    architecture,
    developer,
    market_insight,
    persona,
    personal_task,
    project,
    project_file,
    project_goal,
    project_milestone,
    sprint,
    task,
    task_dependency,
    time_entry,
    user,
    user_story,
    work_item,
)
from models.project import Project
from models.sprint import Sprint
from models.user import User
from models.work_item import WorkItem
from routers.projects import get_work_item_stats_batch
from routers.pulse import _derive_summary
from routers.workitems import get_project_analytics

NOW = datetime(2026, 1, 1, 12, 0, 0)


@pytest.fixture
def db():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(bind=engine, expire_on_commit=False)
    session = Session()
    yield session
    session.close()


@pytest.fixture
def user_row(db):
    u = User(id=1, email="pm@example.com", name="PM", role="admin", hashed_password="x")
    db.add(u)
    db.commit()
    return u


@pytest.fixture
def project_row(db):
    """One project, one sprint, one item of every type.

    Tracked:   user_story done/5, task todo/3, bug in_progress/2,
               change_order done/1  → 4 items, 11 points, 6 done points.
    Untracked: epic in_progress/100, subtask todo/50, test_case todo/7.

    Hours are 10 estimated / 10 logged on every row, so the hours-vs-counts
    asymmetry is measurable: 7 rows total, 6 of them non-epic.
    """
    p = Project(
        id=1,
        name="P",
        description="",
        status="active",
        github_repo_urls=[],
        created_at=NOW,
    )
    db.add(p)
    db.add(Sprint(id=10, project_id=1, name="S1", status="active", start_date=NOW))
    db.commit()

    rows = [
        (100, "user_story", "done", 5),
        (101, "task", "todo", 3),
        (102, "bug", "in_progress", 2),
        (103, "change_order", "done", 1),
        (200, "epic", "in_progress", 100),
        (201, "subtask", "todo", 50),
        (202, "test_case", "todo", 7),
    ]
    for item_id, item_type, status, points in rows:
        db.add(
            WorkItem(
                id=item_id,
                project_id=1,
                sprint_id=10,
                type=item_type,
                title=f"{item_type} {item_id}",
                status=status,
                key=f"PROJ-{item_id}",
                story_points=points,
                estimated_hours=10,
                remaining_hours=0,
                logged_hours=10,
                created_at=NOW,
                completed_at=NOW if status == "done" else None,
            )
        )
    db.commit()
    return p


# ── Analytics ───────────────────────────────────────────────────────────────


def test_analytics_totals_and_distributions_are_tracked_only(db, user_row, project_row):
    a = get_project_analytics(project_id=1, db=db, current_user=user_row)

    assert a["total_items"] == 4
    assert a["total_story_points"] == 11  # not 168
    assert a["completed_points"] == 6

    # Status distribution drops the epic's in_progress and the subtask/test_case todos.
    assert a["status_distribution"] == {"todo": 1, "in_progress": 1, "done": 2}

    # Type distribution only lists tracked types, so its counts sum to total_items.
    assert set(a["type_distribution"]) == {"user_story", "task", "bug", "change_order"}
    assert sum(a["type_distribution"].values()) == a["total_items"]


def test_analytics_velocity_and_burndown_are_tracked_only(db, user_row, project_row):
    a = get_project_analytics(project_id=1, db=db, current_user=user_row)

    assert len(a["velocity_data"]) == 1
    assert a["velocity_data"][0]["committed"] == 11  # not 168
    assert a["velocity_data"][0]["completed"] == 6

    # Burndown counts rows: 4 tracked items, 2 of them done.
    last_day = a["burndown_data"][-1]
    assert last_day["remaining"] + last_day["completed"] == 4
    assert last_day["completed"] == 2


# ── Project cards ───────────────────────────────────────────────────────────


def test_project_stats_batch_is_tracked_only(db, project_row):
    stats = get_work_item_stats_batch([1], db)[1]

    assert stats["total"] == 4
    assert stats["completed"] == 2
    assert stats["by_status"] == {"todo": 1, "in_progress": 1, "done": 2}
    assert stats["total_points"] == 11
    # 2/4, not 2/7 — the epic and its nested rows no longer dilute the project card.
    assert stats["completion_pct"] == 50.0


# ── Admin dashboard ─────────────────────────────────────────────────────────


def test_admin_dashboard_ticket_counts_are_tracked_only(db, project_row):
    from routers.admin import get_dashboard_stats

    stats = get_dashboard_stats(db=db)

    assert stats.total_tickets == 4
    assert stats.tickets_by_status == {
        "backlog": 0,
        "todo": 1,
        "in_progress": 1,
        "in_review": 0,
        "done": 2,
    }
    assert sum(stats.tickets_by_priority.values()) == 4


# ── Pulse ───────────────────────────────────────────────────────────────────


def test_pulse_summary_counts_tracked_but_hours_span_non_epics(db, project_row):
    summary = _derive_summary(project_row, db)

    # Counts + points: tracked types only.
    assert summary["workItems"] == 4
    assert summary["deliveryTotal"] == 4
    assert summary["deliveryCompleted"] == 2
    assert summary["deliveryPct"] == 50
    assert summary["pointsTotal"] == 11
    assert summary["pointsCompleted"] == 6

    # Hours: every NON-EPIC row (6 of them × 10h), because a subtask's hours are
    # its own. The epic's 10h is the only exclusion — it's a rollup of the rest.
    # 60 logged / 60 estimated → 100%.
    assert summary["overallCompletion"] == 100


def test_pulse_hours_exclude_only_the_epic(db, project_row):
    """A lopsided epic must not move the hours figure."""
    epic = db.query(WorkItem).filter(WorkItem.id == 200).first()
    epic.estimated_hours = 9999
    epic.logged_hours = 0
    db.commit()

    summary = _derive_summary(project_row, db)

    # Still 60/60 — the epic's inflated estimate is ignored entirely, so this
    # would read as 1% (60/9999+60) if epics leaked into the hours sums.
    assert summary["overallCompletion"] == 100
