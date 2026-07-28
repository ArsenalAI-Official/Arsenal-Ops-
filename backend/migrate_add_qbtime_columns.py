"""
Migration script for the QuickBooks Time re-point (PROJ-1289).

Adds (nullable — existing rows are unaffected):

  time_entries:
    - qbtime_timesheet_id  BIGINT (indexed — the sync's eligibility
      filter is `IS NULL`, mirroring workforce_entry_id)

The QB Time credential itself is NOT stored in the database — it's the
`QBTIME_ACCESS_TOKEN` env var (see services/workforce_qbtime_client),
so no workforce_integration changes are needed.

Run this on Render to update the database schema. Also works against the
local SQLite dev database (column detection goes through the SQLAlchemy
inspector, which is dialect-agnostic).
"""

import sys

sys.path.append(".")

from sqlalchemy import create_engine, inspect, text

from database import DATABASE_URL


def migrate():
    print("Connecting to database...")
    engine = create_engine(DATABASE_URL)

    existing = {col["name"] for col in inspect(engine).get_columns("time_entries")}

    with engine.connect() as conn:
        if "qbtime_timesheet_id" in existing:
            print("Column 'time_entries.qbtime_timesheet_id' already exists. Skipping.")
        else:
            print("Adding 'qbtime_timesheet_id' column to time_entries...")
            conn.execute(text("ALTER TABLE time_entries ADD COLUMN qbtime_timesheet_id BIGINT"))
        conn.execute(
            text(
                "CREATE INDEX IF NOT EXISTS ix_time_entries_qbtime_timesheet_id "
                "ON time_entries (qbtime_timesheet_id)"
            )
        )
        conn.commit()
    print("Migration completed successfully!")


if __name__ == "__main__":
    migrate()
