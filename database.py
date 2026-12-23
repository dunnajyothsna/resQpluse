from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import text

db = SQLAlchemy()


def _existing_columns(table_name: str) -> set:
    rows = db.session.execute(text(f"PRAGMA table_info({table_name})")).fetchall()
    return {row[1] for row in rows}


def _add_column_if_missing(table_name: str, column_name: str, ddl_type: str):
    if column_name not in _existing_columns(table_name):
        db.session.execute(text(f"ALTER TABLE {table_name} ADD COLUMN {column_name} {ddl_type}"))
        return True
    return False


def _migrate_sqlite_columns():
    """Safely upgrade existing SQLite schema without losing any existing user or project data."""
    if db.engine.dialect.name != "sqlite":
        return

    # users
    _add_column_if_missing("users", "phone", "VARCHAR(32)")
    _add_column_if_missing("users", "department", "VARCHAR(120) DEFAULT 'Emergency Operations'")
    _add_column_if_missing("users", "address", "VARCHAR(255) DEFAULT ''")
    _add_column_if_missing("users", "district", "VARCHAR(100) DEFAULT ''")
    _add_column_if_missing("users", "city", "VARCHAR(100) DEFAULT ''")
    _add_column_if_missing("users", "emergency_contact", "VARCHAR(32) DEFAULT ''")
    _add_column_if_missing("users", "terms_accepted", "BOOLEAN DEFAULT 1")

    # incidents
    _add_column_if_missing("incidents", "vulnerability_level", "VARCHAR(20) DEFAULT 'Moderate'")
    _add_column_if_missing("incidents", "contact_number", "VARCHAR(32) DEFAULT ''")
    _add_column_if_missing("incidents", "image_filename", "VARCHAR(200)")
    _add_column_if_missing("incidents", "verification_status", "VARCHAR(32) DEFAULT 'Verified'")
    _add_column_if_missing("incidents", "rejection_reason", "TEXT")

    # emergency_alerts
    _add_column_if_missing("emergency_alerts", "recipient_user_id", "INTEGER")
    _add_column_if_missing("emergency_alerts", "target_area", "VARCHAR(120) DEFAULT 'All'")
    _add_column_if_missing("emergency_alerts", "is_public_safety", "BOOLEAN DEFAULT 0")

    # resources
    _add_column_if_missing("resources", "location_source", "VARCHAR(24) DEFAULT 'Simulated'")
    _add_column_if_missing("resources", "used_capacity", "INTEGER DEFAULT 0")

    # allocations
    _add_column_if_missing("allocations", "estimated_travel_min", "FLOAT")
    _add_column_if_missing("allocations", "rejected_alternatives_json", "TEXT DEFAULT '[]'")

    # scoring_settings -> upgrade legacy 4-factor 40/30/20/10 default to 5-factor 30/25/20/15/10 once
    added_vuln = _add_column_if_missing("scoring_settings", "vulnerability_weight", "FLOAT DEFAULT 10.0")
    if added_vuln:
        db.session.execute(
            text(
                "UPDATE scoring_settings SET severity_weight=30.0, people_weight=25.0, "
                "time_weight=20.0, risk_weight=15.0, vulnerability_weight=10.0 "
                "WHERE severity_weight=40.0 AND people_weight=30.0 AND time_weight=20.0 AND risk_weight=10.0"
            )
        )

    db.session.commit()


def init_db(app):
    """Initialize SQLAlchemy, create missing tables, and run safe schema migrations."""
    db.init_app(app)
    with app.app_context():
        import models  # noqa: F401 - register models before create_all
        db.create_all()
        _migrate_sqlite_columns()
