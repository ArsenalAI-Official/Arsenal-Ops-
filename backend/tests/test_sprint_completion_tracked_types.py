"""Sprint completion counts only the tracked work-item types.

Only ``EPIC_CHILD_TYPES`` (user_story / task / bug / change_order) represent
real, independently-countable work. An ``epic`` is a rollup container whose
points and hours are derived from its children, and a ``subtask`` /
``test_case`` is counted through its parent — so letting any of them into the
sprint aggregation double-counts the same work and inflates both
``completion_pct`` and the velocity recorded when the sprint is completed.

These tests pin the tracked-types-only behavior for:
  * ``GET /api/workitems/projects/{project_id}/sprints`` (the counts + points +
    completion_pct the Sprint Overview renders), and
  * ``PUT /api/workitems/sprints/{sprint_id}/complete`` (the stored velocity).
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
from routers.workitems import complete_sprint, list_project_sprints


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


def _add_item(db, item_id, item_type, status, points):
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
            estimated_hours=0,
            remaining_hours=0,
            logged_hours=0,
        )
    )


@pytest.fixture
def sprint_with_every_type(db):
    """A sprint holding one item of every type.

    Tracked (counted):   user_story done/5, task todo/3, bug in_progress/2,
                         change_order done/1  → 4 items, 11 points, 6 completed.
    Untracked (ignored): epic done/100, subtask done/50, test_case done/7.

    The untracked points are deliberately huge, so any leak is unmistakable
    rather than an off-by-a-little.
    """
    db.add(
        Project(
            id=1,
            name="P",
            description="",
            status="active",
            github_repo_urls=[],
            created_at=datetime(2026, 1, 1, 12, 0, 0),
        )
    )
    db.add(Sprint(id=10, project_id=1, name="Sprint 1", status="active"))
    db.commit()

    _add_item(db, 100, "user_story", "done", 5)
    _add_item(db, 101, "task", "todo", 3)
    _add_item(db, 102, "bug", "in_progress", 2)
    _add_item(db, 103, "change_order", "done", 1)
    _add_item(db, 200, "epic", "done", 100)
    _add_item(db, 201, "subtask", "done", 50)
    _add_item(db, 202, "test_case", "done", 7)
    db.commit()


def test_sprint_counts_exclude_epic_subtask_and_test_case(db, user_row, sprint_with_every_type):
    result = list_project_sprints(project_id=1, db=db, current_user=user_row)

    assert len(result) == 1
    s = result[0]

    # 4 tracked items, one per tracked type — not the 7 rows in the sprint.
    assert s["total_items"] == 4
    assert s["done_count"] == 2  # user_story + change_order
    assert s["todo_count"] == 1  # task
    assert s["in_progress_count"] == 1  # bug


def test_total_items_counts_in_review_and_backlog(db, user_row, sprint_with_every_type):
    """``total_items`` is every tracked item, not just todo+in_progress+done.

    Regression: it used to be derived as the sum of those three counters, so an
    item in ``in_review`` or ``backlog`` contributed to ``total_points`` but to no
    counter — and moving an item to in_review actually RAISED the
    ``done_count / total_items`` ratio by shrinking the denominator.
    """
    _add_item(db, 104, "user_story", "in_review", 4)
    _add_item(db, 105, "task", "backlog", 6)
    db.commit()

    s = list_project_sprints(project_id=1, db=db, current_user=user_row)[0]

    # 4 from the fixture + the 2 added here.
    assert s["total_items"] == 6
    # The three status counters are unchanged — the new items are in neither.
    assert s["todo_count"] == 1
    assert s["in_progress_count"] == 1
    assert s["done_count"] == 2
    # Progress did not improve by parking work in in_review/backlog.
    assert s["done_count"] / s["total_items"] < 2 / 4
    # And points still cover the same population as total_items.
    assert s["total_points"] == 21  # 11 + 4 + 6


def test_sprint_points_and_completion_pct_exclude_untracked_types(
    db, user_row, sprint_with_every_type
):
    s = list_project_sprints(project_id=1, db=db, current_user=user_row)[0]

    # 5 + 3 + 2 + 1 — NOT 168, which is what leaking the epic/subtask/test_case
    # points in would give.
    assert s["total_points"] == 11
    assert s["completed_points"] == 6  # user_story 5 + change_order 1
    assert s["completion_pct"] == 54.5  # 6 / 11


def test_completed_velocity_excludes_untracked_types(db, user_row, sprint_with_every_type):
    complete_sprint(sprint_id=10, db=db, current_user=user_row)

    completed = db.query(Sprint).filter(Sprint.id == 10).first()
    # Matches completed_points above; would be 163 if epic/subtask/test_case counted.
    assert completed.velocity == 6


def test_sprint_of_only_untracked_types_reports_zero(db, user_row):
    db.add(
        Project(
            id=1,
            name="P",
            description="",
            status="active",
            github_repo_urls=[],
            created_at=datetime(2026, 1, 1, 12, 0, 0),
        )
    )
    db.add(Sprint(id=10, project_id=1, name="Rollups only", status="active"))
    db.commit()
    _add_item(db, 200, "epic", "done", 100)
    _add_item(db, 201, "subtask", "done", 50)
    db.commit()

    s = list_project_sprints(project_id=1, db=db, current_user=user_row)[0]

    assert s["total_items"] == 0
    assert s["total_points"] == 0
    assert s["completed_points"] == 0
    # No tracked work in the sprint, so there's no progress to report — and no
    # division by zero either.
    assert s["completion_pct"] == 0
