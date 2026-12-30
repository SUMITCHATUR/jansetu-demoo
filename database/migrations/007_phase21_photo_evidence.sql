-- Phase 21: private photo evidence and citizen-supplied location/category hints.
-- Additive only; existing grievance data and status history remain unchanged.

ALTER TABLE grievances
    ADD COLUMN IF NOT EXISTS landmark VARCHAR(300);
ALTER TABLE grievances
    ADD COLUMN IF NOT EXISTS citizen_category VARCHAR(120);

CREATE TABLE IF NOT EXISTS grievance_evidence (
    id VARCHAR(32) PRIMARY KEY,
    grievance_id VARCHAR(30) NOT NULL REFERENCES grievances(grievance_id) ON DELETE CASCADE,
    storage_name VARCHAR(40) NOT NULL UNIQUE,
    content_type VARCHAR(50) NOT NULL,
    file_size INTEGER NOT NULL,
    sha256 VARCHAR(64) NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS ix_grievance_evidence_grievance_id
    ON grievance_evidence(grievance_id);
