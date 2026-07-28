"""
Migration script for the QuickBooks Time re-point (PROJ-1289).

Adds (all nullable — existing rows are unaffected):

  workforce_integration:
    - qbtime_token_ciphertext        TEXT
    - qbtime_account_label           VARCHAR(255)
    - qbtime_connected_at            TIMESTAMP
    - qbtime_connected_by_user_id    INTEGER (FK users.id on Postgres)

  time_entries:
    - qbtime_timesheet_id            BIGINT (indexed — the sync's
      eligibility filter is `IS NULL`, mirroring workforce_entry_id)

Run this on Render to update the database schema. Also works against the
local SQLite dev database (column detection goes through the SQLAlchemy
inspector, which is dialect-agnostic).
"""

import sys

sys.path.append(".")

from sqlalchemy import create_engine, inspect, text

from database import DATABASE_URL

# (table, name, type_sql, postgres_only_suffix). SQLite accepts ALTER TABLE
# ADD COLUMN with a REFERENCES clause only under specific conditions, and it
# doesn't enforce it anyway — so the FK clause is applied on Postgres only.
COLUMNS = [
    ("workforce_integration", "qbtime_token_ciphertext", "TEXT", ""),
    ("workforce_integration", "qbtime_account_label", "VARCHAR(255)", ""),
    ("workforce_integration", "qbtime_connected_at", "TIMESTAMP", ""),
    (
        "workforce_integration",
        "qbtime_connected_by_user_id",
        "INTEGER",
        " REFERENCES users(id) ON DELETE SET NULL",
    ),
    ("time_entries", "qbtime_timesheet_id", "BIGINT", ""),
]

INDEXES = [
    (
        "CREATE INDEX IF NOT EXISTS ix_time_entries_qbtime_timesheet_id "
        "ON time_entries (qbtime_timesheet_id)"
    ),
]


def migrate():
    print("Connecting to database...")
    engine = create_engine(DATABASE_URL)
    is_postgres = engine.dialect.name == "postgresql"
    inspector = inspect(engine)
    existing = {
        table: {col["name"] for col in inspector.get_columns(table)}
        for table in {t for t, *_ in COLUMNS}
    }

    with engine.connect() as conn:
        for table, name, type_sql, fk_suffix in COLUMNS:
            if name in existing[table]:
                print(f"Column '{table}.{name}' already exists. Skipping.")
                continue
            suffix = fk_suffix if is_postgres else ""
            print(f"Adding '{name}' column to {table}...")
            conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {type_sql}{suffix}"))
        for index_sql in INDEXES:
            conn.execute(text(index_sql))
        conn.commit()
    print("Migration completed successfully!")


if __name__ == "__main__":
    migrate()
