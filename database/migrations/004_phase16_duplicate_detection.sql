-- Phase 16: live grievance duplicate candidates and officer-confirmed incident groups.
-- Additive and idempotent; original grievance rows and citizen IDs are preserved.

ALTER TABLE grievances
    ADD COLUMN IF NOT EXISTS duplicate_detection_status VARCHAR(50);

CREATE TABLE IF NOT EXISTS incident_groups (
    id SERIAL PRIMARY KEY,
    group_id VARCHAR(40) NOT NULL UNIQUE,
    created_by VARCHAR(100) NOT NULL DEFAULT 'Duplicate Detection',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS duplicate_candidates (
    id SERIAL PRIMARY KEY,
    pair_key VARCHAR(70) NOT NULL UNIQUE,
    original_grievance_id VARCHAR(30) NOT NULL REFERENCES grievances(grievance_id),
    matched_grievance_id VARCHAR(30) NOT NULL REFERENCES grievances(grievance_id),
    semantic_similarity DOUBLE PRECISION NOT NULL,
    location_match_score DOUBLE PRECISION,
    time_proximity_score DOUBLE PRECISION NOT NULL,
    category_match_score DOUBLE PRECISION,
    combined_heuristic_score DOUBLE PRECISION NOT NULL,
    embedding_model VARCHAR(200) NOT NULL,
    review_status VARCHAR(50) NOT NULL DEFAULT 'POSSIBLE_DUPLICATE',
    detected_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    reviewer_id VARCHAR(100),
    decision_reason TEXT,
    decided_at TIMESTAMPTZ
);

CREATE TABLE IF NOT EXISTS complaint_incident_relations (
    id SERIAL PRIMARY KEY,
    incident_group_pk INTEGER NOT NULL REFERENCES incident_groups(id),
    grievance_id VARCHAR(30) NOT NULL UNIQUE REFERENCES grievances(grievance_id),
    related_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS ix_duplicate_candidates_original
    ON duplicate_candidates(original_grievance_id);
CREATE INDEX IF NOT EXISTS ix_duplicate_candidates_matched
    ON duplicate_candidates(matched_grievance_id);
CREATE INDEX IF NOT EXISTS ix_duplicate_candidates_review_status
    ON duplicate_candidates(review_status);
CREATE INDEX IF NOT EXISTS ix_complaint_incident_relations_group
    ON complaint_incident_relations(incident_group_pk);
