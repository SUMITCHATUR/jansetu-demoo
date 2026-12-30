import logging
import os

from sqlalchemy import Engine, inspect, text

from database import Base, engine
import models


logger = logging.getLogger("uvicorn.error")

MIGRATION_VERSIONS = [
    "001_phase13_policy_agent",
    "002_phase14_action_agent",
    "003_phase15_case_memory",
    "004_phase16_duplicate_detection",
    "005_phase17_sla_monitoring",
    "006_phase18_langfuse_observability",
    "007_phase21_photo_evidence",
    "008_responsible_ai_priority_assessment",
    "009_phase_d_directory_source_metadata",
    "010_server_side_intake_confirmation",
]
PHASE_H_DEMO_MIGRATION_VERSION = "011_phase_h_demo_scenario_metadata"
PHASE_I_B_DEMO_MIGRATION_VERSION = "012_phase_i_b_demo_scenario_metadata_repair"
AUTHENTICATION_MIGRATION_VERSION = "013_authentication_foundation"
TRACKING_CREDENTIALS_MIGRATION_VERSION = "014_citizen_tracking_credentials"
DISTRICT_SCOPING_MIGRATION_VERSION = "015_collector_district_scoping"
AUTO_RESOLUTION_MIGRATION_VERSION = "016_controlled_ai_auto_resolution"
AI_INTAKE_ASSESSMENT_MIGRATION_VERSION = "017_ai_intake_assessment"
POLICY_REGISTRY_DEMO_MIGRATION_VERSION = "018_policy_versioned_registry"
POLICY_APPLICATIONS_DEMO_MIGRATION_VERSION = "019_policy_applications_demo"
TASK_WORKFLOW_MIGRATION_VERSION = "020_extension03_task_workflow"

_GRIEVANCE_ADDITIVE_COLUMNS = [
    ("landmark", "VARCHAR(300)"),
    ("citizen_category", "VARCHAR(120)"),
    ("policy_status", "VARCHAR(50)"),
    ("category_id", "VARCHAR(50)"),
    ("department_id", "VARCHAR(50)"),
    ("sla_days", "INTEGER"),
    ("due_at", "TIMESTAMPTZ"),
    ("identity_hiding_required", "BOOLEAN"),
    ("requires_human_review", "BOOLEAN NOT NULL DEFAULT FALSE"),
    ("review_reason", "TEXT"),
    ("policy_evidence", "JSONB"),
    ("policy_decided_at", "TIMESTAMPTZ"),
    ("assigned_officer", "VARCHAR(120)"),
    ("officer_assignment_status", "VARCHAR(50)"),
    ("case_memory_status", "VARCHAR(40)"),
    ("duplicate_detection_status", "VARCHAR(50)"),
    ("sla_status", "VARCHAR(30)"),
    ("priority_assessment", "JSONB"),
    ("ai_intake_assessment", "JSONB"),
    ("tracking_credential_hash", "VARCHAR(64)"),
    ("district_id", "VARCHAR(50)"),
    ("answers_json", "JSONB"),
    ("officer_note", "TEXT"),
    ("reopen_count", "INTEGER NOT NULL DEFAULT 0"),
    ("task_mode", "VARCHAR(20) NOT NULL DEFAULT 'SINGLE'"),
]

_GRIEVANCE_EVIDENCE_ADDITIVE_COLUMNS = [
    ("evidence_role", "VARCHAR(20)"),
    # Extension 04: private, validated capture metadata extracted at upload.
    ("capture_metadata", "JSONB"),
]

_INTAKE_CONFIRMATION_ADDITIVE_COLUMNS = [
    ("ai_intake_assessment", "JSONB"),
]

_AUDIT_LOG_ADDITIVE_COLUMNS = [
    ("status", "VARCHAR(30) NOT NULL DEFAULT 'SUCCESS'"),
]

_DEPARTMENT_DIRECTORY_ADDITIVE_COLUMNS = [
    ("source_metadata", "JSONB"),
]


def _apply_missing_columns(
    conn,
    inspector,
    existing_tables: set[str],
    table_name: str,
    columns: list[tuple[str, str]],
    dialect: str,
    applied: list[str],
) -> None:
    if table_name not in existing_tables:
        return
    existing_cols = {col["name"] for col in inspector.get_columns(table_name)}
    for col_name, col_ddl in columns:
        if col_name not in existing_cols:
            if dialect == "postgresql":
                conn.execute(
                    text(f"ALTER TABLE {table_name} ADD COLUMN IF NOT EXISTS {col_name} {col_ddl}")
                )
            else:
                sqlite_ddl = (
                    col_ddl.replace("TIMESTAMPTZ", "DATETIME")
                    .replace("JSONB", "JSON")
                    .replace("FALSE", "0")
                )
                conn.execute(
                    text(f"ALTER TABLE {table_name} ADD COLUMN {col_name} {sqlite_ddl}")
                )
            applied.append(f"{table_name}.{col_name}")


def _validate_demo_database_identity(target_engine: Engine) -> bool:
    execution_mode = os.getenv("JANSETU_EXECUTION_MODE", "").strip().upper()
    if execution_mode == "JUDGING_MODE":
        if os.getenv("DB_NAME") != "jansetu_judging":
            raise RuntimeError(
                "Judging migration guard rejected a non-judging configured database; "
                "expected jansetu_judging."
            )
        if target_engine.url.database != "jansetu_judging":
            raise RuntimeError(
                "Judging migration guard rejected a non-judging target; "
                "expected jansetu_judging."
            )
        if target_engine.dialect.name != "postgresql":
            raise RuntimeError(
                "Judging schema migrations require the resolved PostgreSQL jansetu_judging database."
            )
        with target_engine.connect() as conn:
            resolved_database = conn.execute(text("SELECT current_database()")).scalar_one()
        if resolved_database != "jansetu_judging":
            raise RuntimeError(
                "Judging migration guard rejected the resolved database; expected jansetu_judging."
            )
        return False

    demo_mode = os.getenv("JANSETU_DEMO_MODE", "").strip().lower() in {
        "1",
        "true",
        "yes",
    }
    if not demo_mode:
        return False
    if os.getenv("DB_NAME") != "jansetu_demo":
        raise RuntimeError(
            "Demo migration guard rejected a non-demo configured database; "
            "expected jansetu_demo."
        )
    if target_engine.url.database != "jansetu_demo":
        raise RuntimeError(
            "Demo migration guard rejected a non-demo target; "
            "expected jansetu_demo."
        )
    if target_engine.dialect.name != "postgresql":
        raise RuntimeError(
            "Demo schema migrations require the resolved PostgreSQL jansetu_demo database."
        )
    with target_engine.connect() as conn:
        resolved_database = conn.execute(text("SELECT current_database()")).scalar_one()
    if resolved_database != "jansetu_demo":
        raise RuntimeError(
            "Demo migration guard rejected the resolved database; expected jansetu_demo."
        )
    return True


def _apply_phase_i_b_demo_migration(conn, applied: list[str]) -> None:
    already_recorded = conn.execute(
        text("SELECT 1 FROM schema_migrations WHERE version = :v"),
        {"v": PHASE_I_B_DEMO_MIGRATION_VERSION},
    ).first()
    if already_recorded:
        return

    conn.execute(
        text("ALTER TABLE grievances ADD COLUMN IF NOT EXISTS data_origin VARCHAR(30)")
    )
    applied.append("grievances.data_origin")
    conn.execute(
        text(
            "ALTER TABLE grievances "
            "ADD COLUMN IF NOT EXISTS demo_scenario_key VARCHAR(100)"
        )
    )
    applied.append("grievances.demo_scenario_key")
    conn.execute(
        text(
            "CREATE UNIQUE INDEX IF NOT EXISTS "
            "uq_grievances_demo_scenario_key ON grievances(demo_scenario_key)"
        )
    )
    conn.execute(
        text("INSERT INTO schema_migrations (version) VALUES (:v)"),
        {"v": PHASE_I_B_DEMO_MIGRATION_VERSION},
    )
    applied.append(f"recorded:{PHASE_I_B_DEMO_MIGRATION_VERSION}")


def _apply_policy_registry_demo_migration(conn, applied: list[str]) -> None:
    """Demo-only: create the versioned policy registry tables.

    Never runs for JUDGING_MODE: the caller only invokes this inside the
    ``demo_mode`` branch, and ``_validate_demo_database_identity`` already
    proved the target is the PostgreSQL ``jansetu_demo`` database.
    """
    already_recorded = conn.execute(
        text("SELECT 1 FROM schema_migrations WHERE version = :v"),
        {"v": POLICY_REGISTRY_DEMO_MIGRATION_VERSION},
    ).first()
    if already_recorded:
        return

    from policy_registry import PolicyRegistryBase

    PolicyRegistryBase.metadata.create_all(bind=conn)
    applied.append("policy_registry.tables")
    conn.execute(
        text("INSERT INTO schema_migrations (version) VALUES (:v)"),
        {"v": POLICY_REGISTRY_DEMO_MIGRATION_VERSION},
    )
    applied.append(f"recorded:{POLICY_REGISTRY_DEMO_MIGRATION_VERSION}")


def _apply_policy_applications_demo_migration(conn, applied: list[str]) -> None:
    """Demo-only: create the policy application history table.

    Same guards as the Phase 1 registry migration: only invoked inside the
    ``demo_mode`` + PostgreSQL branch after the registry tables exist.
    """
    already_recorded = conn.execute(
        text("SELECT 1 FROM schema_migrations WHERE version = :v"),
        {"v": POLICY_APPLICATIONS_DEMO_MIGRATION_VERSION},
    ).first()
    if already_recorded:
        return

    from policy_registry import PolicyRegistryBase

    PolicyRegistryBase.metadata.create_all(bind=conn)
    applied.append("policy_applications.table")
    conn.execute(
        text("INSERT INTO schema_migrations (version) VALUES (:v)"),
        {"v": POLICY_APPLICATIONS_DEMO_MIGRATION_VERSION},
    )
    applied.append(f"recorded:{POLICY_APPLICATIONS_DEMO_MIGRATION_VERSION}")


def _apply_authentication_migration(conn, applied: list[str]) -> None:
    if conn.dialect.name == "postgresql":
        already_recorded = conn.execute(
            text("SELECT 1 FROM schema_migrations WHERE version = :v"),
            {"v": AUTHENTICATION_MIGRATION_VERSION},
        ).first()
        if already_recorded:
            if not inspect(conn).has_table(models.AuthUser.__tablename__):
                raise RuntimeError(
                    "Authentication migration is recorded but auth_users is missing."
                )
            return

    auth_table = models.AuthUser.__table__
    existed = inspect(conn).has_table(auth_table.name)
    auth_table.create(bind=conn, checkfirst=True)
    if not existed:
        applied.append("created:auth_users")
    if conn.dialect.name == "postgresql":
        conn.execute(
            text("INSERT INTO schema_migrations (version) VALUES (:v)"),
            {"v": AUTHENTICATION_MIGRATION_VERSION},
        )
        applied.append(f"recorded:{AUTHENTICATION_MIGRATION_VERSION}")


def _apply_district_scoping_migration(conn, applied: list[str]) -> None:
    if conn.dialect.name != "postgresql":
        return
    already_recorded = conn.execute(
        text("SELECT 1 FROM schema_migrations WHERE version = :v"),
        {"v": DISTRICT_SCOPING_MIGRATION_VERSION},
    ).first()
    if already_recorded:
        return

    existing_tables = set(inspect(conn).get_table_names())
    if "auth_users" in existing_tables:
        auth_columns = {
            column["name"] for column in inspect(conn).get_columns("auth_users")
        }
        if "district_id" not in auth_columns:
            conn.execute(
                text(
                    "ALTER TABLE auth_users "
                    "ADD COLUMN IF NOT EXISTS district_id VARCHAR(50)"
                )
            )
            applied.append("auth_users.district_id")
        conn.execute(
            text(
                "CREATE INDEX IF NOT EXISTS ix_auth_users_district_active "
                "ON auth_users(district_id, is_active)"
            )
        )

    if "grievances" in existing_tables:
        grievance_columns = {
            column["name"] for column in inspect(conn).get_columns("grievances")
        }
        if "district_id" not in grievance_columns:
            conn.execute(
                text(
                    "ALTER TABLE grievances "
                    "ADD COLUMN IF NOT EXISTS district_id VARCHAR(50)"
                )
            )
            applied.append("grievances.district_id")
        conn.execute(
            text(
                "CREATE INDEX IF NOT EXISTS ix_grievances_district_status "
                "ON grievances(district_id, status)"
            )
        )

    conn.execute(
        text("INSERT INTO schema_migrations (version) VALUES (:v)"),
        {"v": DISTRICT_SCOPING_MIGRATION_VERSION},
    )
    applied.append(f"recorded:{DISTRICT_SCOPING_MIGRATION_VERSION}")


def _apply_controlled_auto_resolution_migration(conn, applied: list[str]) -> None:
    dialect = conn.dialect.name
    inspector = inspect(conn)
    if dialect == "postgresql":
        already_recorded = conn.execute(
            text("SELECT 1 FROM schema_migrations WHERE version = :v"),
            {"v": AUTO_RESOLUTION_MIGRATION_VERSION},
        ).first()
        if already_recorded:
            category_columns = {
                column["name"]
                for column in inspector.get_columns("category_master_entries")
            }
            if (
                "auto_resolution_allowed" not in category_columns
                or not inspector.has_table(models.AutoResolutionEvidence.__tablename__)
            ):
                raise RuntimeError(
                    "Auto-resolution migration is recorded but its schema is incomplete."
                )
            evidence_columns = {
                column["name"]
                for column in inspector.get_columns(
                    models.AutoResolutionEvidence.__tablename__
                )
            }
            if "category_policy_source" not in evidence_columns:
                raise RuntimeError(
                    "Auto-resolution evidence provenance schema is incomplete."
                )
            return

    category_table = "category_master_entries"
    if not inspector.has_table(category_table):
        raise RuntimeError("Category Master table is required for migration 016.")
    category_columns = {
        column["name"] for column in inspector.get_columns(category_table)
    }
    if "auto_resolution_allowed" not in category_columns:
        if dialect == "postgresql":
            conn.execute(
                text(
                    "ALTER TABLE category_master_entries "
                    "ADD COLUMN IF NOT EXISTS auto_resolution_allowed "
                    "BOOLEAN NOT NULL DEFAULT FALSE"
                )
            )
        else:
            conn.execute(
                text(
                    "ALTER TABLE category_master_entries "
                    "ADD COLUMN auto_resolution_allowed BOOLEAN NOT NULL DEFAULT FALSE"
                )
            )
        applied.append("category_master_entries.auto_resolution_allowed")

    evidence_table = models.AutoResolutionEvidence.__table__
    evidence_existed = inspector.has_table(evidence_table.name)
    evidence_table.create(bind=conn, checkfirst=True)
    if not evidence_existed:
        applied.append(f"created:{evidence_table.name}")
    evidence_columns = {
        column["name"]
        for column in inspect(conn).get_columns(evidence_table.name)
    }
    if "category_policy_source" not in evidence_columns:
        if dialect == "postgresql":
            conn.execute(
                text(
                    "ALTER TABLE auto_resolution_evidence "
                    "ADD COLUMN IF NOT EXISTS category_policy_source "
                    "VARCHAR(255) NOT NULL DEFAULT 'unknown'"
                )
            )
        else:
            conn.execute(
                text(
                    "ALTER TABLE auto_resolution_evidence "
                    "ADD COLUMN category_policy_source "
                    "VARCHAR(255) NOT NULL DEFAULT 'unknown'"
                )
            )
        applied.append("auto_resolution_evidence.category_policy_source")

    if dialect == "postgresql":
        conn.execute(
            text("INSERT INTO schema_migrations (version) VALUES (:v)"),
            {"v": AUTO_RESOLUTION_MIGRATION_VERSION},
        )
        applied.append(f"recorded:{AUTO_RESOLUTION_MIGRATION_VERSION}")


def _apply_ai_intake_assessment_migration(conn, applied: list[str]) -> None:
    if conn.dialect.name != "postgresql":
        return
    already_recorded = conn.execute(
        text("SELECT 1 FROM schema_migrations WHERE version = :v"),
        {"v": AI_INTAKE_ASSESSMENT_MIGRATION_VERSION},
    ).first()
    if already_recorded:
        return

    conn.execute(
        text("INSERT INTO schema_migrations (version) VALUES (:v)"),
        {"v": AI_INTAKE_ASSESSMENT_MIGRATION_VERSION},
    )
    applied.append(f"recorded:{AI_INTAKE_ASSESSMENT_MIGRATION_VERSION}")


def _apply_task_workflow_migration(conn, applied: list[str]) -> None:
    """Extension 03: create department_tasks, task_handoffs, task_prerequisites, and task_dependency_rules tables."""
    dialect = conn.dialect.name

    if dialect == "postgresql":
        already_recorded = conn.execute(
            text("SELECT 1 FROM schema_migrations WHERE version = :v"),
            {"v": TASK_WORKFLOW_MIGRATION_VERSION},
        ).first()
        if already_recorded:
            return

    # department_tasks table
    if dialect == "postgresql":
        conn.execute(
            text(
                """
                CREATE TABLE IF NOT EXISTS department_tasks (
                    id SERIAL PRIMARY KEY,
                    grievance_id VARCHAR(30) NOT NULL REFERENCES grievances(grievance_id) ON DELETE CASCADE,
                    task_id VARCHAR(30) NOT NULL UNIQUE,
                    department_id VARCHAR(50),
                    department_name VARCHAR(120),
                    category_id VARCHAR(50),
                    category_name VARCHAR(120),
                    status VARCHAR(50) NOT NULL DEFAULT 'PENDING',
                    assigned_officer VARCHAR(120),
                    officer_assignment_status VARCHAR(50),
                    deadline TIMESTAMPTZ,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    completed_at TIMESTAMPTZ,
                    dependency_key VARCHAR(30),
                    hand_off_count INTEGER NOT NULL DEFAULT 0,
                    is_primary BOOLEAN NOT NULL DEFAULT FALSE
                )
                """
            )
        )
    else:
        conn.execute(
            text(
                """
                CREATE TABLE IF NOT EXISTS department_tasks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    grievance_id VARCHAR(30) NOT NULL,
                    task_id VARCHAR(30) NOT NULL UNIQUE,
                    department_id VARCHAR(50),
                    department_name VARCHAR(120),
                    category_id VARCHAR(50),
                    category_name VARCHAR(120),
                    status VARCHAR(50) NOT NULL DEFAULT 'PENDING',
                    assigned_officer VARCHAR(120),
                    officer_assignment_status VARCHAR(50),
                    deadline DATETIME,
                    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    completed_at DATETIME,
                    dependency_key VARCHAR(30),
                    hand_off_count INTEGER NOT NULL DEFAULT 0,
                    is_primary BOOLEAN NOT NULL DEFAULT 0
                )
                """
            )
        )
    applied.append("created:department_tasks")

    for index_sql in [
        "CREATE INDEX IF NOT EXISTS ix_department_tasks_grievance_id ON department_tasks(grievance_id)",
        "CREATE INDEX IF NOT EXISTS ix_department_tasks_department_id ON department_tasks(department_id)",
        "CREATE INDEX IF NOT EXISTS ix_department_tasks_status ON department_tasks(status)",
        "CREATE INDEX IF NOT EXISTS ix_department_tasks_dependency_key ON department_tasks(dependency_key)",
    ]:
        try:
            conn.execute(text(index_sql))
        except Exception:
            pass
    applied.append("indexes:department_tasks")

    # task_handoffs table
    if dialect == "postgresql":
        conn.execute(
            text(
                """
                CREATE TABLE IF NOT EXISTS task_handoffs (
                    id SERIAL PRIMARY KEY,
                    task_id VARCHAR(30) NOT NULL REFERENCES department_tasks(task_id) ON DELETE CASCADE,
                    from_department_id VARCHAR(50),
                    from_department_name VARCHAR(120),
                    to_department_id VARCHAR(50),
                    to_department_name VARCHAR(120),
                    hand_off_reason TEXT,
                    performed_by VARCHAR(100) NOT NULL,
                    hand_offed_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    idempotency_key VARCHAR(180) NOT NULL UNIQUE
                )
                """
            )
        )
    else:
        conn.execute(
            text(
                """
                CREATE TABLE IF NOT EXISTS task_handoffs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    task_id VARCHAR(30) NOT NULL,
                    from_department_id VARCHAR(50),
                    from_department_name VARCHAR(120),
                    to_department_id VARCHAR(50),
                    to_department_name VARCHAR(120),
                    hand_off_reason TEXT,
                    performed_by VARCHAR(100) NOT NULL,
                    hand_offed_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    idempotency_key VARCHAR(180) NOT NULL UNIQUE
                )
                """
            )
        )
    applied.append("created:task_handoffs")

    try:
        conn.execute(
            text(
                "CREATE INDEX IF NOT EXISTS ix_task_handoffs_task_id ON task_handoffs(task_id)"
            )
        )
    except Exception:
        pass
    applied.append("indexes:task_handoffs")

    # task_prerequisites table (new in E03 redesign)
    if dialect == "postgresql":
        conn.execute(
            text(
                """
                CREATE TABLE IF NOT EXISTS task_prerequisites (
                    id SERIAL PRIMARY KEY,
                    task_id VARCHAR(30) NOT NULL REFERENCES department_tasks(task_id) ON DELETE CASCADE,
                    prerequisite_task_id VARCHAR(30) NOT NULL REFERENCES department_tasks(task_id) ON DELETE CASCADE,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    CONSTRAINT uq_task_prerequisites UNIQUE (task_id, prerequisite_task_id)
                )
                """
            )
        )
    else:
        conn.execute(
            text(
                """
                CREATE TABLE IF NOT EXISTS task_prerequisites (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    task_id VARCHAR(30) NOT NULL,
                    prerequisite_task_id VARCHAR(30) NOT NULL,
                    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    UNIQUE (task_id, prerequisite_task_id)
                )
                """
            )
        )
    applied.append("created:task_prerequisites")

    for index_sql in [
        "CREATE INDEX IF NOT EXISTS ix_task_prerequisites_task_id ON task_prerequisites(task_id)",
        "CREATE INDEX IF NOT EXISTS ix_task_prerequisites_prerequisite_task_id ON task_prerequisites(prerequisite_task_id)",
    ]:
        try:
            conn.execute(text(index_sql))
        except Exception:
            pass

    # task_dependency_rules table (new in E03 redesign)
    if dialect == "postgresql":
        conn.execute(
            text(
                """
                CREATE TABLE IF NOT EXISTS task_dependency_rules (
                    id SERIAL PRIMARY KEY,
                    category_id VARCHAR(50) NOT NULL,
                    step_order INTEGER NOT NULL,
                    department_id VARCHAR(50) NOT NULL,
                    department_name VARCHAR(120) NOT NULL,
                    prerequisite_step_orders JSONB NOT NULL DEFAULT '[]',
                    is_primary BOOLEAN NOT NULL DEFAULT FALSE,
                    is_active BOOLEAN NOT NULL DEFAULT TRUE,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    CONSTRAINT uq_task_dep_rules_cat_step UNIQUE (category_id, step_order)
                )
                """
            )
        )
    else:
        conn.execute(
            text(
                """
                CREATE TABLE IF NOT EXISTS task_dependency_rules (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    category_id VARCHAR(50) NOT NULL,
                    step_order INTEGER NOT NULL,
                    department_id VARCHAR(50) NOT NULL,
                    department_name VARCHAR(120) NOT NULL,
                    prerequisite_step_orders JSON NOT NULL DEFAULT '[]',
                    is_primary BOOLEAN NOT NULL DEFAULT 0,
                    is_active BOOLEAN NOT NULL DEFAULT 1,
                    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    UNIQUE (category_id, step_order)
                )
                """
            )
        )
    applied.append("created:task_dependency_rules")

    try:
        conn.execute(
            text(
                "CREATE INDEX IF NOT EXISTS ix_task_dependency_rules_category_id "
                "ON task_dependency_rules(category_id)"
            )
        )
    except Exception:
        pass

    if dialect == "postgresql":
        conn.execute(
            text("INSERT INTO schema_migrations (version) VALUES (:v)"),
            {"v": TASK_WORKFLOW_MIGRATION_VERSION},
        )
        applied.append(f"recorded:{TASK_WORKFLOW_MIGRATION_VERSION}")


def _apply_tracking_credentials_migration(conn, applied: list[str]) -> None:
    if conn.dialect.name == "postgresql":
        already_recorded = conn.execute(
            text("SELECT 1 FROM schema_migrations WHERE version = :v"),
            {"v": TRACKING_CREDENTIALS_MIGRATION_VERSION},
        ).first()
        if already_recorded:
            columns = {
                column["name"] for column in inspect(conn).get_columns("grievances")
            }
            if "tracking_credential_hash" not in columns:
                raise RuntimeError(
                    "Tracking credential migration is recorded but its column is missing."
                )
            return

    columns = {column["name"] for column in inspect(conn).get_columns("grievances")}
    if "tracking_credential_hash" not in columns:
        if conn.dialect.name == "postgresql":
            conn.execute(
                text(
                    "ALTER TABLE grievances ADD COLUMN IF NOT EXISTS "
                    "tracking_credential_hash VARCHAR(64)"
                )
            )
        else:
            conn.execute(
                text(
                    "ALTER TABLE grievances ADD COLUMN "
                    "tracking_credential_hash VARCHAR(64)"
                )
            )
        applied.append("grievances.tracking_credential_hash")

    conn.execute(
        text(
            "CREATE UNIQUE INDEX IF NOT EXISTS "
            "uq_grievances_tracking_credential_hash "
            "ON grievances(tracking_credential_hash)"
        )
    )
    if conn.dialect.name == "postgresql":
        conn.execute(
            text("INSERT INTO schema_migrations (version) VALUES (:v)"),
            {"v": TRACKING_CREDENTIALS_MIGRATION_VERSION},
        )
        applied.append(f"recorded:{TRACKING_CREDENTIALS_MIGRATION_VERSION}")


def run_additive_migrations(target_engine: Engine = engine) -> list[str]:
    """
    Safely apply additive schema migrations without dropping tables or deleting data.
    """
    demo_mode = _validate_demo_database_identity(target_engine)

    applied: list[str] = []

    auth_table = models.AuthUser.__table__
    Base.metadata.create_all(
        bind=target_engine,
        tables=[
            table
            for table in Base.metadata.sorted_tables
            if table is not auth_table
        ],
    )

    dialect = target_engine.dialect.name
    inspector = inspect(target_engine)
    existing_tables = set(inspector.get_table_names())

    with target_engine.begin() as conn:
        if dialect == "postgresql":
            conn.execute(
                text(
                    """
                    CREATE TABLE IF NOT EXISTS schema_migrations (
                        version VARCHAR(100) PRIMARY KEY,
                        applied_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                    )
                    """
                )
            )

        _apply_missing_columns(
            conn, inspector, existing_tables, "grievances", _GRIEVANCE_ADDITIVE_COLUMNS, dialect, applied
        )
        _apply_missing_columns(
            conn,
            inspector,
            existing_tables,
            "intake_draft_confirmations",
            _INTAKE_CONFIRMATION_ADDITIVE_COLUMNS,
            dialect,
            applied,
        )
        if "grievances" in existing_tables:
            conn.execute(
                text(
                    "CREATE INDEX IF NOT EXISTS ix_grievances_sla_status "
                    "ON grievances(sla_status)"
                )
            )
            conn.execute(
                text(
                    "CREATE UNIQUE INDEX IF NOT EXISTS "
                    "uq_grievances_tracking_credential_hash "
                    "ON grievances(tracking_credential_hash)"
                )
            )
        _apply_missing_columns(
            conn, inspector, existing_tables, "audit_logs", _AUDIT_LOG_ADDITIVE_COLUMNS, dialect, applied
        )
        _apply_missing_columns(
            conn,
            inspector,
            existing_tables,
            "department_directory_entries",
            _DEPARTMENT_DIRECTORY_ADDITIVE_COLUMNS,
            dialect,
            applied,
        )
        _apply_missing_columns(
            conn,
            inspector,
            existing_tables,
            "grievance_evidence",
            _GRIEVANCE_EVIDENCE_ADDITIVE_COLUMNS,
            dialect,
            applied,
        )

        if demo_mode:
            existing_cols = {
                col["name"] for col in inspect(conn).get_columns("grievances")
            }
            for col_name, col_ddl in (
                ("data_origin", "VARCHAR(30)"),
                ("demo_scenario_key", "VARCHAR(100)"),
            ):
                if col_name not in existing_cols:
                    conn.execute(
                        text(
                            f"ALTER TABLE grievances ADD COLUMN IF NOT EXISTS "
                            f"{col_name} {col_ddl}"
                        )
                    )
                    applied.append(f"grievances.{col_name}")
            conn.execute(
                text(
                    "CREATE UNIQUE INDEX IF NOT EXISTS "
                    "uq_grievances_demo_scenario_key "
                    "ON grievances(demo_scenario_key)"
                )
            )

        if dialect == "postgresql":
            for version in MIGRATION_VERSIONS:
                already_recorded = conn.execute(
                    text("SELECT 1 FROM schema_migrations WHERE version = :v"),
                    {"v": version},
                ).first()
                if not already_recorded:
                    conn.execute(
                        text("INSERT INTO schema_migrations (version) VALUES (:v)"),
                        {"v": version},
                    )
                    applied.append(f"recorded:{version}")
            if demo_mode:
                already_recorded = conn.execute(
                    text("SELECT 1 FROM schema_migrations WHERE version = :v"),
                    {"v": PHASE_H_DEMO_MIGRATION_VERSION},
                ).first()
                if not already_recorded:
                    conn.execute(
                        text("INSERT INTO schema_migrations (version) VALUES (:v)"),
                        {"v": PHASE_H_DEMO_MIGRATION_VERSION},
                    )
                    applied.append(f"recorded:{PHASE_H_DEMO_MIGRATION_VERSION}")
                _apply_phase_i_b_demo_migration(conn, applied)
                _apply_policy_registry_demo_migration(conn, applied)
                _apply_policy_applications_demo_migration(conn, applied)

        _apply_authentication_migration(conn, applied)
        _apply_tracking_credentials_migration(conn, applied)
        _apply_district_scoping_migration(conn, applied)
        _apply_controlled_auto_resolution_migration(conn, applied)
        _apply_ai_intake_assessment_migration(conn, applied)
        _apply_task_workflow_migration(conn, applied)

    if applied:
        logger.info("Applied additive database migrations: %s", ", ".join(applied))
    return applied


if __name__ == "__main__":
    result = run_additive_migrations()
    print("Migration completed:", result or "already up to date")
