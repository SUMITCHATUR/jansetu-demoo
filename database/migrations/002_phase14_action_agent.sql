-- Phase 14: Autonomous Action Agent Additive Migration
-- Safe, idempotent, additive-only migration. Never drops tables or deletes records.

-- Additive officer assignment columns on grievances
ALTER TABLE grievances ADD COLUMN IF NOT EXISTS assigned_officer VARCHAR(120);
ALTER TABLE grievances ADD COLUMN IF NOT EXISTS officer_assignment_status VARCHAR(50);

-- Additive status column on audit_logs
ALTER TABLE audit_logs ADD COLUMN IF NOT EXISTS status VARCHAR(30) NOT NULL DEFAULT 'SUCCESS';

-- Department Directory for verified officer assignment
CREATE TABLE IF NOT EXISTS department_directory_entries (
    id SERIAL PRIMARY KEY,
    officer_id VARCHAR(50) NOT NULL,
    officer_name VARCHAR(120) NOT NULL,
    department_id VARCHAR(50),
    department VARCHAR(120) NOT NULL,
    jurisdiction JSONB,
    role VARCHAR(100),
    contact_channel VARCHAR(120),
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS ix_dept_dir_department ON department_directory_entries(department);
CREATE INDEX IF NOT EXISTS ix_dept_dir_is_active ON department_directory_entries(is_active);

-- Idempotent Action Agent execution ledger
CREATE TABLE IF NOT EXISTS action_executions (
    id SERIAL PRIMARY KEY,
    idempotency_key VARCHAR(120) NOT NULL UNIQUE,
    grievance_id VARCHAR(30) NOT NULL,
    action_name VARCHAR(80) NOT NULL,
    actor VARCHAR(100) NOT NULL DEFAULT 'Action Agent',
    status VARCHAR(30) NOT NULL,
    attempt_count INTEGER NOT NULL DEFAULT 1,
    details TEXT,
    error_message TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS ix_action_executions_grievance_id ON action_executions(grievance_id);
CREATE INDEX IF NOT EXISTS ix_action_executions_status ON action_executions(status);

-- Persisted Notification events (dev mock adapter / webhook)
CREATE TABLE IF NOT EXISTS notifications (
    id SERIAL PRIMARY KEY,
    idempotency_key VARCHAR(120) NOT NULL UNIQUE,
    grievance_id VARCHAR(30) NOT NULL,
    recipient_role VARCHAR(50) NOT NULL,
    recipient_name VARCHAR(120) NOT NULL,
    channel VARCHAR(50) NOT NULL,
    delivery_status VARCHAR(40) NOT NULL,
    message TEXT NOT NULL,
    payload JSONB,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS ix_notifications_grievance_id ON notifications(grievance_id);
