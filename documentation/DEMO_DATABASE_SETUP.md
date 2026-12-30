# JanSetu Demo Environment

The isolated demo database is `jansetu_demo`. The production database
`dragon_breath` and regular Chroma storage must never be used for demo work.
This document describes configuration and a pre-migration checklist; it does not
authorize or perform database changes.

## Explicit demo configuration

The backend selects demo configuration only when the process has
`JANSETU_DEMO_MODE=true` before application modules are imported. In that mode,
`backend/environment.py` reads only `backend/.env.demo`, disables dotenv
interpolation, removes inherited application/service settings, and validates
the demo target before creating the SQLAlchemy engine. It does not load
`backend/.env`. The same loader is used by observability configuration, and the
Gemini intake loader selects `.env.demo` in demo mode. Demo startup also refuses
to proceed if the already-existing demo Chroma directory or SQLite file is
missing; it does not create an empty store.

Required `.env.demo` settings include:

- `DB_USER`, `DB_PASSWORD`, `DB_HOST`, `DB_PORT`, and `DB_NAME=jansetu_demo`
- `AUTH_TOKEN_SECRET` with at least 32 UTF-8 bytes
- `CHROMA_PERSIST_DIR=./chroma_data_demo`
- `CHROMA_COLLECTION_NAME=historical_grievances_synthetic`
- `SLA_SCHEDULER_ENABLED=false`
- `JANSETU_DEMO_DISTRICT_ID` from an organizer-approved/configured district source
  before provisioning a collector

The backend also checks that the SQLAlchemy engine database is `jansetu_demo`.
Before any startup migration, the existing migration guard checks PostgreSQL
`current_database()` and aborts unless it is `jansetu_demo`.

Generate a new, non-production signing secret locally and write it directly to
the ignored demo config file. Do not copy a production/regular secret, print
the value, or commit `.env.demo`:

```powershell
$secret = & .venv\Scripts\python.exe -c "import secrets; print(secrets.token_urlsafe(48))"
if ($LASTEXITCODE -ne 0) { throw "Secret generation failed." }
[System.IO.File]::AppendAllText(
  (Join-Path $PWD 'backend\.env.demo'),
  "AUTH_TOKEN_SECRET=$secret`r`n"
)
Remove-Variable secret
```

Use this only when the key is absent; replace/rotate an existing key through a
secure local procedure rather than appending a duplicate setting. Treat the
file as a secret and restrict local access. A missing or short key prevents
demo application startup. `GEMINI_API_KEY` is not inherited from the regular
environment; configure a separate demo-only key in `.env.demo` if live Gemini
intake or summaries are required. The current demo configuration has no
`AUTH_TOKEN_SECRET` or Gemini API key.

## Staff account preparation

Use `backend/bootstrap_admin.py` only for the first administrator. After the
approved migration has created `auth_users`, run it interactively from
`backend/` with demo mode explicitly selected:

```powershell
$env:JANSETU_DEMO_MODE = "true"
..\.venv\Scripts\python.exe bootstrap_admin.py
```

For subsequent staff accounts, use `backend/staff_provisioning.py`:

```powershell
$env:JANSETU_DEMO_MODE = "true"
..\.venv\Scripts\python.exe staff_provisioning.py
```

Both tools require a terminal and exact database-name confirmation. The
provisioning CLI additionally checks the PostgreSQL `current_database()`,
requires an active administrator's username/password for authorization, reads
passwords with `getpass`, and never echoes credentials. It uses the existing
Argon2id account creation helper and active Department Directory validation.
Creating another ADMIN requires a separate typed confirmation. Neither tool
executes migrations.

The current AuthUser model has no per-user district column; the prototype treats
one isolated database/deployment as one district. A collector provisioning
request therefore requires `JANSETU_DEMO_DISTRICT_ID` and an exact typed
confirmation of that configured ID, and collector accounts cannot be assigned a
department. This is not multi-district isolation and the ID is not persisted on
each user. Do not provision collectors unless the database contains only the
single approved district and its identifier comes from an authoritative
organizer/deployment source. Multi-district collector scope needs a separate
schema and query-authorization design.

The first-admin tool checks configured, engine, and PostgreSQL database
identities and refuses if an administrator already exists. Do not run either
tool before migration approval or against production. The local demo
configuration currently has no verified district identifier.

## Jurisdiction data readiness

Automatic category routing expects Category Master records to provide a
`jurisdiction` list of approved location strings. Department Directory records
also use `jurisdiction: list[str] | None`. Matching normalizes text and accepts
a unique exact/contained location match; the explicit wildcard `All` means
district-wide coverage. Empty, unmatched, or ambiguous coverage fails closed
to jurisdiction verification/human review.

The local organizer pack explicitly labels its records as synthetic and
unverified. Its 30-row `grievance_category_master.csv` has no jurisdiction
column. Its 20-row `department_directory.csv` contains a synthetic
`jurisdiction_mapping`, not approved official coverage. Do not convert these
sample values into authoritative routing data. The previously inspected active
Category Master has 30 rows without usable jurisdiction values. Enabling
automatic routing requires an organizer-authorized/authoritative mapping of
each active category and department to the approved wards/localities (or
explicitly confirmed district-wide scope), with validated category-to-
department associations.

Run the read-only validator from the repository root against provided files:

```powershell
.venv\Scripts\python.exe backend\jurisdiction_validation.py `
  --categories datasets\organizer_pack\grievance_category_master.csv `
  --departments datasets\organizer_pack\department_directory.csv
```

It reports missing coverage, category-to-directory department/jurisdiction
mismatches, lexically overlapping labels that the matcher may find ambiguous,
and explicit district-wide wildcard use. It reads CSV/JSON sources only and
prints JSON to stdout; it does not edit datasets or make an authority claim.
Passing validation establishes structural consistency only, not that any
jurisdiction is official or accurate.

## Chroma read-only verification

The configured demo path is `backend/chroma_data_demo/` and the required
collection is `historical_grievances_synthetic`. A read-only SQLite inspection
of only `backend/chroma_data_demo/chroma.sqlite3` confirmed the collection
exists, has dimension 384, and contains 800 embedding records. Its collection
metadata contains the `hnsw:space` key. The organizer pack identifies its
historical data as synthetic. This check used SQLite URI `mode=ro` and
`query_only`; it did not instantiate a Chroma client or modify the store.
Never point demo configuration to `backend/chroma_data/`.

## Pending migrations and execution warning

The last read-only inspection of `jansetu_demo` found versions 001–012 recorded
and these migrations pending:

- `013_authentication_foundation`: creates `auth_users` with unique username,
  role and department constraints, active status, timestamps, and role/
  department indexes.
- `014_citizen_tracking_credentials`: adds nullable
  `grievances.tracking_credential_hash VARCHAR(64)` and unique index
  `uq_grievances_tracking_credential_hash`.

Existing grievance rows remain compatible: the new tracking hash is nullable
and no credential is generated for legacy rows. Both migration functions are
called by the normal runner and write their ledger records after their schema
operations, inside the runner's PostgreSQL transaction. PostgreSQL transactional
DDL means a failure in that transaction rolls back its changes. There is no
documented down-migration or rollback script; recovery should use a verified
pre-migration demo backup/snapshot, not manual destructive SQL.

**Backend startup automatically runs the normal migration runner. Do not start
Uvicorn or invoke `demo_db_setup.py` until migrations are explicitly approved.**
The normal runner is not limited to 013/014: before/alongside these versions it
also creates missing model tables (excluding `auth_users`), reconciles additive
columns on grievances, audit logs, and department-directory entries, and
ensures indexes. `Base.metadata.create_all` runs before the runner's explicit
transaction, so a failure in later migration work does not roll back tables
created by that earlier call.

The runner first checks demo identity, then `Base.metadata.create_all` may
create missing model tables and indexes outside the explicit transaction.
Column/index reconciliation, ledger updates, and migration functions 013 then
014 execute in the explicit transaction. Thus partial schema changes are
possible if the earlier `create_all` succeeds and the later transaction fails;
the transactional 013/014 work itself is ordered and rolled back together on
PostgreSQL failure. The runner is additive, but its complete schema effect must
be reviewed rather than assuming only the two ledger versions will change.

Before any future approved execution:

1. Confirm a restorable backup/snapshot of the isolated demo database.
2. Confirm `.env.demo` contains only demo DB/service settings and a newly
   generated non-production auth secret.
3. Verify `DB_NAME=jansetu_demo`, engine database `jansetu_demo`, and
   `SELECT current_database()` returns `jansetu_demo`.
4. Read the migration ledger and confirm 001–012 are recorded and only 013/014
   are pending; review the runner's additional additive reconciliation.
5. Obtain explicit migration approval, then use only the documented demo
   configuration. Startup itself executes migrations, so it is not a
   read-only readiness probe.
6. After successful migration, re-check the ledger/schema read-only before
   bootstrapping a demo administrator. Provision staff only through a supported
   secured procedure.

No migration or staff account has been executed or provisioned as part of this
readiness remediation.

## Judging execution mode

The application distinguishes `LOCAL_TEST_MODE` from `JUDGING_MODE` using
`JANSETU_EXECUTION_MODE`. `LOCAL_TEST_MODE` may use the synthetic organizer
pack and existing demo assets. It must never be presented as official judging
policy or as a source of judge answers.

`JUDGING_MODE` is fail-closed and requires a separate process environment file,
`backend/.env.judging`. It requires:

- `JANSETU_EXECUTION_MODE=JUDGING_MODE`
- `DB_NAME=jansetu_judging`
- `CHROMA_PERSIST_DIR=./chroma_data_judging`
- `CHROMA_COLLECTION_NAME=historical_grievances_evaluation`
- `SLA_SCHEDULER_ENABLED=false`
- A separate demo-only auth secret of at least 32 UTF-8 bytes

The normal startup lifespan refuses to run migrations in judging mode and does
not create or reset the evaluation database or Chroma path. Synthetic organizer
CSV imports, synthetic Department Directory imports, 800-record historical
indexing/reindexing, and synthetic RAG retrieval are rejected. The existing
`jansetu_demo` database and `backend/chroma_data_demo/` storage are untouched.

Judging mode does not require an organizer CSV or other external policy dataset.
If approved application-configured policy data is later installed, source and
dataset-version metadata may be retained, but no external dataset is mandatory
for startup. Synthetic organizer Category Master and Department Directory
imports are prohibited. Empty policy data leaves routing unapproved and routes
uncertain cases to human review.

## Migration 015 recovery plan
\n+Before migration 015, create a restorable PostgreSQL backup/snapshot and
record active counts for `auth_users`, `grievances`, and the migration ledger.
The migration adds only nullable `district_id` columns and indexes plus a
district role constraint; it does not delete or backfill existing records.
\n+If migration 015 fails:
\n+1. Stop application startup and any migration process.\n+2. Confirm whether PostgreSQL transaction rollback left no migration changes.\n+3. Restore from the snapshot only if a partial or inconsistent schema remains.\n+4. Re-run migration 015 only after the target and migration ledger are verified.\n+\n+If Collector district provisioning fails after migration:\n+\n+1. Do not retry with a password reset or account recreation.\n+2. Preserve the existing username, password hash, role, and active status.\n+3. Update only `auth_users.district_id` through the guarded staff-provisioning\n+   update helper after an active administrator confirms the target database.\n+4. Use `EVAL-DISTRICT-NANDED` only after the approved district configuration is\n+   confirmed.\n+\n+Dropping migration 015 columns is destructive and is not a normal rollback\n+procedure. Forward recovery should leave both columns and indexes intact,\n+keep existing `district_id` values unchanged, and populate only records that\n+have verified jurisdiction evidence.\n*** End Patch
\n+## Migration 015 Controlled Recovery Plan
\n+Before migration 015:
\n+1. Create a restorable PostgreSQL backup or snapshot.
2. Record active counts for `auth_users`, `grievances`, `category_master_entries`,
   `department_directory_entries`, and `schema_migrations`.
3. Record the existing migration ledger and confirm 015 is absent.
4. Confirm the target with `SELECT current_database()` before any migration process.
\n+Post-migration verification:
\n+1. Confirm migration 015 is recorded once.
2. Confirm `district_id` exists on `auth_users` and `grievances`.
3. Confirm district indexes exist.
4. Confirm existing grievance and account counts are unchanged.
5. Confirm existing accounts and newly provisioned Collectors are handled by
   the role/district constraints.
\n+If migration fails:
\n+1. Stop application startup and migration processes.
2. Inspect whether PostgreSQL rolled back the transaction.
3. Restore from the pre-migration snapshot only if the schema is partial or
   inconsistent.
4. Re-run migration 015 only after database identity and ledger verification.
\n+If Collector provisioning fails:
\n+1. Preserve the existing username, password hash, role and active status.
2. Update only `auth_users.district_id` using an admin-authorized, interactive,
   target-confirmed update.
3. Never recreate or reset the account.
\n+Dropping migration 015 columns is destructive and is not a supported rollback.
Forward recovery should leave existing values intact and set districts only
from independently verified jurisdiction evidence.\n*** End Patch
