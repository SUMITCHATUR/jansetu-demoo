# Migration 015 Recovery Plan

## Before migration

1. Create a restorable PostgreSQL backup or snapshot.
2. Record active counts for `auth_users`, `grievances`, active Category Master
   entries, active Department Directory entries, and `schema_migrations`.
3. Confirm the migration ledger does not contain
   `015_collector_district_scoping`.
4. Confirm PostgreSQL `current_database()` is `jansetu_judging`.
5. Confirm no Client or migration process can target another database.

## Migration behavior

Migration 015 is additive:

- Adds nullable `auth_users.district_id VARCHAR(50)`.
- Adds nullable `grievances.district_id VARCHAR(50)`.
- Adds `ix_auth_users_district_active`.
- Adds `ix_grievances_district_status`.
- Records `015_collector_district_scoping` in `schema_migrations`.

The migration does not backfill districts and does not modify existing
account, password, grievance, status, or jurisdiction records.

## If migration fails

1. Stop application startup and migration processes.
2. Inspect the migration ledger and PostgreSQL schema.
3. Prefer PostgreSQL transaction rollback or snapshot recovery over manual
   column removal.
4. Do not manually remove the ledger entry if columns remain or schema state
   is inconsistent.
5. Re-run only after database identity and migration ledger verification.

## If Collector provisioning fails

1. Preserve the existing username, password hash, role, and active status.
2. Use the guarded existing-Collector update helper.
3. Require an active administrator and exact database identity confirmation.
4. Update only `district_id`.
5. Retry the identical district update remains idempotent.

## Recovery restrictions

Dropping `district_id` columns is destructive and is not normal rollback.
Forward recovery must preserve existing data and assign districts only from
independently verified jurisdiction evidence.
