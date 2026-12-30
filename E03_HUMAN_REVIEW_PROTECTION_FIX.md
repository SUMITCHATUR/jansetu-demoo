# E03 Human-Review Protection — Security Closure Status

**Last updated:** 2026-12-30  
**Status:** CODE CHANGES ONLY — NOT fully verified, NOT activated. Tests were NOT RUN because test execution is not yet authorized.

---

## 1. Safety Boundaries Observed

- No PostgreSQL connection was opened or queried.
- No database was modified, migrated, repaired, or cleaned.
- No `pytest` or other test command was executed.
- No backend/frontend service was restarted.
- No `.env` or configuration file was edited.
- Existing working-tree changes were preserved.
- Frozen E01, E02, E07, and RBAC implementation modules were not modified.

**Files changed for this closure:**

1. `backend/task_router.py`
2. `backend/tests/test_extension03_human_review_protection.py`
3. `E03_HUMAN_REVIEW_PROTECTION_FIX.md`

---

## 2. Exact Routes Protected

All task mutation guards run before any task mutation or commit. If the linked
`Grievance.requires_human_review` flag is true, the request is rejected with
HTTP `403` and a detail message containing the operation name, `blocked`, and
`requires human review clearance`.

### Admin task routes

| Route | Read/Write | Behavior when `requires_human_review=True` |
|---|---|---|
| `GET /admin/grievances/{grievance_id}/tasks` | Read | Allowed (admin inspection unaffected) |
| `GET /admin/tasks/{task_id}` | Read | Allowed (admin inspection unaffected) |
| `POST /admin/grievances/{grievance_id}/tasks` | Task creation/decomposition | **Blocked** by `_check_human_review_clearance(..., "create_tasks")` |
| `PATCH /admin/tasks/{task_id}/status` | Status update/completion | **Blocked** by `_check_human_review_clearance(..., "update_task_status")` |
| `POST /admin/tasks/{task_id}/handoff` | Task handoff | **Blocked** by `_check_human_review_clearance(..., "handoff_task")` |

### Officer task routes

| Route | Read/Write | Behavior when `requires_human_review=True` |
|---|---|---|
| `GET /officer/tasks/queue` | Read | Flagged grievances excluded by SQL join filter `Grievance.requires_human_review == False` |
| `GET /officer/tasks/{task_id}` | Read | **Blocked** by `_check_human_review_clearance(..., "view_task")` |
| `PATCH /officer/tasks/{task_id}/status` | Status update/completion | **Blocked** by `_check_human_review_clearance(..., "update_task_status")` before mutation |
| `POST /officer/tasks/{task_id}/handoff` | Task handoff | **Blocked** by `_check_human_review_clearance(..., "handoff_task")` before mutation |

No `DELETE` task routes exist. Repository inspection found no other officer or
admin task-mutation routes outside `backend/task_router.py`.

### Role behavior

- **Department officer:** cannot view, update, complete, or hand off tasks while
  human review is pending; the queue excludes those tasks.
- **Admin:** may still list/view tasks for oversight, but cannot create,
  update, complete, or hand off tasks until the explicit review workflow is
  completed. Admin authorization does not bypass the workflow gate.
- **Blocked requests:** do not change task status, handoff count, task mode, or
  `requires_human_review`, and do not create new tasks or handoff records.

---

## 3. Explicit Clearance Behavior

The E03 task routes never clear or overwrite `requires_human_review`. For the
E03 task workflow, clearance is performed through the existing explicit,
auditable, admin-only endpoint:

`POST /admin/grievances/{grievance_id}/complete-review`

Implementation: `backend/policy_router.py::complete_human_review` (existing E01
code, not modified here).

Exact behavior:

1. Requires an authenticated `ADMIN` principal (`require_admin`); officer or
   other roles receive `403`.
2. Requires `HumanReviewCompletionRequest` with a non-blank `note`
   (1–1000 characters after trimming).
3. Looks up the grievance with `SELECT ... FOR UPDATE`; returns `404` if absent.
4. Returns `409` if `requires_human_review` is already false.
5. Sets `grievance.requires_human_review = False`.
6. Writes an `AuditLog` row:
   - `action = "HUMAN_REVIEW_COMPLETED"`
   - `entity_type = "grievance"`
   - `entity_id = grievance_id`
   - `performed_by = admin username`
   - `details = "Human review completed. Note: <note>"`
   - `status = "SUCCESS"`
7. Commits the flag change and audit log in the same transaction.
8. Returns `{"grievance_id", "review_state": "COMPLETED", "requires_human_review": false, "status": <unchanged>}`.
9. Does **not** resolve or otherwise change the grievance status.

After that endpoint succeeds, admin task creation/status/handoff and officer
task access/status/handoff proceed normally, subject to existing RBAC,
injection-screening, task-dependency, and resolution safeguards.

### Existing resolution safeguard preserved

`PATCH /officer/grievances/{grievance_id}/status` remains unchanged in
`backend/main.py`: a transition to `Resolved` is rejected with `403` while
`requires_human_review` is true, even for an admin and even if tasks are marked
complete. The E03 task guards do not alter this resolution gate.

---

## 4. Test Isolation Architecture

`backend/tests/test_extension03_human_review_protection.py` was redesigned to
make PostgreSQL access structurally unavailable to its fixtures:

1. **No original session dependency calls**
   - Removed `db_session = next(get_db())`.
   - The test file never calls the original `get_db()`, never imports or calls
     `SessionLocal`, and never reads or uses `database.engine`.
   - It imports only `Base` and the original `get_db` function reference as the
     FastAPI dependency-override key.

2. **In-memory SQLite shared across threads**
   - Creates `sqlite+pysqlite:///:memory:` with:
     - `StaticPool`
     - `connect_args={"check_same_thread": False}`
   - One SQLite engine is created per test; schema lives only in memory and is
     disposed after the test.

3. **Hard SQLite dialect guard**
   - `_assert_sqlite_engine()` raises `RuntimeError` unless both
     `engine.dialect.name == "sqlite"` and `engine.url.get_backend_name() == "sqlite"`.
   - The guard runs immediately after engine creation and again on every session
     yielded by the dependency override.

4. **Single injected session factory**
   - One `sessionmaker(autocommit=False, autoflush=False, expire_on_commit=False)`
     is bound to the in-memory test engine.
   - `app.dependency_overrides[get_db]` yields sessions from that factory.
   - Every fixture (`admin_user`, `officer_user`, grievance/task fixtures, and
     test assertions) uses short-lived sessions from the same fixture-supplied
     factory; no fixture uses an original application session.

5. **Schema created from metadata**
   - `models` and `main` (including routers/models required by the test paths)
     are imported before `Base.metadata.create_all(bind=test_engine, checkfirst=True)`.
   - Tests therefore rely on model metadata, not PostgreSQL migrations or the
     legacy database schema.

6. **Application lifespan disabled**
   - The fixture replaces `app.router.lifespan_context` with a no-op async
     context manager (`_isolated_test_lifespan`) before entering `TestClient`.
   - The original lifespan (which may run migrations/warmups/schedulers) is not
     executed; the previous lifespan and dependency overrides are restored
     after each test.

7. **Fixture data corrected for current models**
   - `admin_user` has `department_id=None`, `district_id=None`.
   - `officer_user` has `department_id="D001"`, `district_id=None`, satisfying
     `ck_auth_users_district_by_role`.
   - Tests use actual FastAPI paths (`/officer/tasks/...`, `/admin/tasks/...`,
     `/admin/grievances/.../complete-review`, `/officer/grievances/.../status`)
     without the invalid `/api` test prefix.

### Structural PostgreSQL prevention summary

For these tests, API requests resolve `get_db` to the injected in-memory SQLite
session factory; lifespan is a no-op; all direct fixture/test database work goes
through that same SQLite factory; and any accidental non-SQLite engine fails
hard. There is no fixture reference to original `get_db()`, `SessionLocal`, or
`database.engine`.

**Architectural caveat:** importing `main`/`database` still constructs the lazy
module-level PostgreSQL engine object from environment settings, because
`backend/database.py` was not changed under the no-config-change constraint.
The new tests never call or check out that engine.

---

## 5. Tests Added — NOT RUN

The rewritten isolated test file covers:

- Officer queue excludes flagged-grievance tasks.
- Officer cannot view flagged tasks; can view normal tasks.
- Officer cannot update status or complete flagged tasks; can update normal tasks.
- Officer cannot hand off flagged tasks; can hand off normal tasks.
- Admin can view flagged tasks but cannot create tasks, update status, or hand
  off flagged tasks.
- Blocked mutations leave task state and `requires_human_review=True` unchanged.
- Admin cannot resolve a flagged grievance even when its task is completed.
- Admin `complete-review` clears the flag, writes the `HUMAN_REVIEW_COMPLETED`
  audit log with note/actor, and leaves grievance status unchanged.
- Officer cannot call `complete-review` or clear the flag.
- Admin can create tasks, update task status, and hand off after `complete-review`.
- Officer can view and update tasks after admin completes review.
- Error messages include operation name, blocked status, clearance requirement,
  and admin workflow guidance.

**TESTS NOT RUN:** No test execution was authorized in this task, so no pytest
command was run and no pass/fail result is claimed. Earlier reported 27/27 E03
and 70/70 regression runs predate these changes and do not verify them.

**E03 is not claimed fully verified or activated.** Authorized execution of the
isolated tests and review are still required.

---

## 6. Previous Possible `auth_users` Writes in `dragon_breath` Remain Unverified

The earlier broken version of
`backend/tests/test_extension03_human_review_protection.py` used
`db_session = next(get_db())`, which bypassed FastAPI's SQLite dependency
override and opened a session from the application's original `SessionLocal`
bound to PostgreSQL database `dragon_breath` (from `backend/.env`).

That old version committed fixture rows directly on that session, including
`AuthUser` IDs `10000` (admin) and `10001` (officer), before later attempting
grievance/task fixtures that failed against the reported missing
`grievances.data_origin` column. Whether those `auth_users` INSERTs actually
committed and persisted in `dragon_breath` remains **unverified**. No database
connection or read query was performed during this closure, so this document
does not claim zero previous writes occurred.

---

## 7. Unresolved Gaps and Caveats

1. **New tests not executed:** all new isolated admin/officer tests remain
   unverified until an authorized test run is permitted.
2. **Non-E03 flag-clearing paths remain:** outside `task_router.py`, existing
   code can still set `requires_human_review=False`:
   - `POST /admin/grievances/{grievance_id}/re-evaluate-policy` via
     `policy_router.py` / `_persist_decision_to_grievance` can write the new
     policy decision's `requires_human_review` value.
   - `POST /admin/incident-groups/{group_id}/assign-primary` in
     `duplicate_router.py` clears the flag for duplicate/review-related reasons.
   These non-E03 modules were not modified here to avoid touching frozen /
   unrelated workflows and existing regression behavior. If "only
   complete-review may clear the flag" is required globally rather than for E03
   task operations, those endpoints need a separate security decision/change.
3. **Legacy schema mismatch unaddressed:** the reported missing
   `grievances.data_origin` column in `dragon_breath` was not inspected or
   repaired. The isolated tests avoid this by creating SQLite schema from
   metadata.
4. **Lazy PostgreSQL engine object still created at import:** `database.py`
   remains unchanged and constructs the module-level PostgreSQL engine from
   `.env`; tests do not use it, but any future test that calls original
   `get_db()`/`SessionLocal` directly could bypass the override again.
5. **No activation:** no service was restarted and no deployment/migration was
   performed.
