-- Phase 15: RAG-Powered Case Memory Agent Additive Migration
-- Safe, idempotent, additive-only migration. Never drops tables or deletes records.

ALTER TABLE grievances ADD COLUMN IF NOT EXISTS case_memory_status VARCHAR(40);

CREATE TABLE IF NOT EXISTS historical_grievance_datasets (
    id SERIAL PRIMARY KEY,
    dataset_name VARCHAR(150) NOT NULL,
    source_format VARCHAR(20) NOT NULL,
    dataset_reference VARCHAR(255),
    record_count INTEGER NOT NULL DEFAULT 0,
    indexed_count INTEGER NOT NULL DEFAULT 0,
    embedding_model VARCHAR(200),
    raw_payload JSONB,
    field_mapping JSONB,
    imported_by VARCHAR(100) NOT NULL DEFAULT 'District Admin',
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS historical_grievance_records (
    id SERIAL PRIMARY KEY,
    dataset_id INTEGER NOT NULL REFERENCES historical_grievance_datasets(id),
    source_grievance_id VARCHAR(80) NOT NULL UNIQUE,
    complaint_text TEXT NOT NULL,
    masked_complaint_text TEXT NOT NULL,
    category VARCHAR(120),
    subcategory VARCHAR(120),
    department VARCHAR(120),
    location VARCHAR(300),
    submission_date VARCHAR(50),
    resolution_date VARCHAR(50),
    status VARCHAR(60) NOT NULL DEFAULT 'Resolved',
    resolution TEXT,
    masked_resolution TEXT,
    sensitive BOOLEAN NOT NULL DEFAULT FALSE,
    dataset_reference VARCHAR(255),
    language VARCHAR(40),
    extra_metadata JSONB,
    indexed_in_chroma BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS ix_hist_records_dataset_id ON historical_grievance_records(dataset_id);
CREATE INDEX IF NOT EXISTS ix_hist_records_category ON historical_grievance_records(category);
CREATE INDEX IF NOT EXISTS ix_hist_records_sensitive ON historical_grievance_records(sensitive);

CREATE TABLE IF NOT EXISTS case_memory_retrievals (
    id SERIAL PRIMARY KEY,
    grievance_id VARCHAR(30) NOT NULL UNIQUE,
    history_status VARCHAR(40) NOT NULL,
    query_text TEXT NOT NULL,
    query_language VARCHAR(40),
    embedding_model VARCHAR(200),
    similarity_threshold DOUBLE PRECISION NOT NULL DEFAULT 0.45,
    top_k INTEGER NOT NULL DEFAULT 3,
    matched_count INTEGER NOT NULL DEFAULT 0,
    sensitive_excluded_count INTEGER NOT NULL DEFAULT 0,
    pii_masked BOOLEAN NOT NULL DEFAULT TRUE,
    matches_json JSONB,
    contextual_summary TEXT,
    summary_model VARCHAR(100),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS ix_case_memory_grievance_id ON case_memory_retrievals(grievance_id);
CREATE INDEX IF NOT EXISTS ix_case_memory_history_status ON case_memory_retrievals(history_status);
