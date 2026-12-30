-- Phase 13: Policy Agent & Grievance Category Master Additive Migration
-- Safe, idempotent, additive-only migration. Never drops tables or deletes records.

CREATE TABLE IF NOT EXISTS schema_migrations (
    version VARCHAR(100) PRIMARY KEY,
    applied_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- Additive policy decision columns on existing grievances table
ALTER TABLE grievances ADD COLUMN IF NOT EXISTS policy_status VARCHAR(50);
ALTER TABLE grievances ADD COLUMN IF NOT EXISTS category_id VARCHAR(50);
ALTER TABLE grievances ADD COLUMN IF NOT EXISTS department_id VARCHAR(50);
ALTER TABLE grievances ADD COLUMN IF NOT EXISTS sla_days INTEGER;
ALTER TABLE grievances ADD COLUMN IF NOT EXISTS due_at TIMESTAMPTZ;
ALTER TABLE grievances ADD COLUMN IF NOT EXISTS identity_hiding_required BOOLEAN;
ALTER TABLE grievances ADD COLUMN IF NOT EXISTS requires_human_review BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE grievances ADD COLUMN IF NOT EXISTS review_reason TEXT;
ALTER TABLE grievances ADD COLUMN IF NOT EXISTS policy_evidence JSONB;
ALTER TABLE grievances ADD COLUMN IF NOT EXISTS policy_decided_at TIMESTAMPTZ;

-- Preserved uploaded Category Master datasets
CREATE TABLE IF NOT EXISTS category_master_datasets (
    id SERIAL PRIMARY KEY,
    filename VARCHAR(255),
    source_format VARCHAR(20) NOT NULL,
    raw_content TEXT NOT NULL,
    field_mapping JSONB,
    record_count INTEGER NOT NULL DEFAULT 0,
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    uploaded_by VARCHAR(100) NOT NULL DEFAULT 'Admin',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- Normalized validated Category Master entries
CREATE TABLE IF NOT EXISTS category_master_entries (
    id SERIAL PRIMARY KEY,
    dataset_id INTEGER NOT NULL REFERENCES category_master_datasets(id),
    category_id VARCHAR(50) NOT NULL,
    category VARCHAR(120) NOT NULL,
    subcategory VARCHAR(120),
    department_id VARCHAR(50),
    department VARCHAR(120) NOT NULL,
    jurisdiction JSONB,
    sla_days INTEGER NOT NULL,
    sensitive BOOLEAN NOT NULL DEFAULT FALSE,
    identity_hiding_required BOOLEAN NOT NULL DEFAULT FALSE,
    default_officer VARCHAR(120),
    keywords JSONB,
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS ix_category_master_entries_dataset_id ON category_master_entries(dataset_id);
CREATE INDEX IF NOT EXISTS ix_category_master_entries_category_id ON category_master_entries(category_id);
CREATE INDEX IF NOT EXISTS ix_category_master_entries_is_active ON category_master_entries(is_active);
