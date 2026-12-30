import ast
from pathlib import Path


MIGRATIONS_PATH = Path(__file__).resolve().parents[1] / "migrations.py"


def _migration_ast():
    return ast.parse(MIGRATIONS_PATH.read_text(encoding="utf-8"))


def _function(tree, name):
    return next(
        node
        for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name == name
    )


def _call_name(call):
    if isinstance(call.func, ast.Name):
        return call.func.id
    if isinstance(call.func, ast.Attribute):
        return call.func.attr
    return ""


def _string_call_lines(function, phrase):
    lines = []
    for node in ast.walk(function):
        if isinstance(node, ast.Call) and any(
            isinstance(child, ast.Constant)
            and isinstance(child.value, str)
            and phrase in child.value
            for child in ast.walk(node)
        ):
            lines.append(node.lineno)
    return lines


def test_identity_guard_precedes_create_all_and_create_all_is_outside_runner_transaction():
    tree = _migration_ast()
    runner = _function(tree, "run_additive_migrations")
    guard_line = min(
        node.lineno
        for node in ast.walk(runner)
        if isinstance(node, ast.Call)
        and _call_name(node) == "_validate_demo_database_identity"
    )
    create_all_line = min(
        node.lineno
        for node in ast.walk(runner)
        if isinstance(node, ast.Call) and _call_name(node) == "create_all"
    )
    transaction = next(
        node
        for node in runner.body
        if isinstance(node, ast.With)
        and any(
            isinstance(context.context_expr, ast.Call)
            and _call_name(context.context_expr) == "begin"
            for context in node.items
        )
    )

    assert guard_line < create_all_line < transaction.lineno
    assert "Base.metadata.create_all" in MIGRATIONS_PATH.read_text(encoding="utf-8")


def test_authentication_and_tracking_migrations_run_in_order_inside_transaction():
    tree = _migration_ast()
    runner = _function(tree, "run_additive_migrations")
    transaction = next(
        node
        for node in runner.body
        if isinstance(node, ast.With)
        and any(
            isinstance(context.context_expr, ast.Call)
            and _call_name(context.context_expr) == "begin"
            for context in node.items
        )
    )
    calls = [
        node
        for node in ast.walk(transaction)
        if isinstance(node, ast.Call)
    ]
    migration_call_lines = {
        _call_name(node): node.lineno
        for node in calls
        if _call_name(node)
        in {
            "_apply_authentication_migration",
            "_apply_tracking_credentials_migration",
        }
    }

    assert (
        migration_call_lines["_apply_authentication_migration"]
        < migration_call_lines["_apply_tracking_credentials_migration"]
    )


def test_migration_ledger_inserts_follow_each_migration_schema_change():
    tree = _migration_ast()
    auth_migration = _function(tree, "_apply_authentication_migration")
    tracking_migration = _function(tree, "_apply_tracking_credentials_migration")

    auth_table_create = min(
        node.lineno
        for node in ast.walk(auth_migration)
        if isinstance(node, ast.Call) and _call_name(node) == "create"
    )
    auth_ledger_insert = min(
        _string_call_lines(auth_migration, "INSERT INTO schema_migrations")
    )
    tracking_alter = min(
        _string_call_lines(tracking_migration, "ALTER TABLE grievances")
    )
    tracking_index = min(
        _string_call_lines(tracking_migration, "CREATE UNIQUE INDEX IF NOT EXISTS")
    )
    tracking_ledger_insert = min(
        _string_call_lines(tracking_migration, "INSERT INTO schema_migrations")
    )

    assert auth_table_create < auth_ledger_insert
    assert tracking_alter < tracking_index < tracking_ledger_insert


def test_ai_intake_assessment_migration_is_additive_for_both_tables():
    source = MIGRATIONS_PATH.read_text(encoding="utf-8")
    assert 'AI_INTAKE_ASSESSMENT_MIGRATION_VERSION = "017_ai_intake_assessment"' in source
    assert '("ai_intake_assessment", "JSONB")' in source
    assert '"intake_draft_confirmations"' in source
    assert "_INTAKE_CONFIRMATION_ADDITIVE_COLUMNS" in source
    assert "_apply_ai_intake_assessment_migration(conn, applied)" in source


def test_transaction_reflections_use_bound_connection_not_engine():
    tree = _migration_ast()
    runner = _function(tree, "run_additive_migrations")
    transaction = next(
        node
        for node in runner.body
        if isinstance(node, ast.With)
        and any(
            isinstance(context.context_expr, ast.Call)
            and _call_name(context.context_expr) == "begin"
            for context in node.items
        )
    )

    engine_inspections = []
    for node in ast.walk(transaction):
        if not isinstance(node, ast.Call):
            continue
        if _call_name(node) != "inspect":
            continue
        if not node.args:
            continue
        arg = node.args[0]
        if isinstance(arg, ast.Name) and arg.id == "target_engine":
            engine_inspections.append(node.lineno)

    source = MIGRATIONS_PATH.read_text(encoding="utf-8")
    assert engine_inspections == []
    assert 'inspect(conn).get_columns("grievances")' in source
