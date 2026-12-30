-- Phase 17: rule-based SLA state, alert history, and escalation events.
-- Additive and idempotent; existing grievance deadlines and records are retained.

ALTER TABLE grievances
    ADD COLUMN IF NOT EXISTS sla_status VARCHAR(30);
CREATE INDEX IF NOT EXISTS ix_grievances_sla_status ON grievances(sla_status);

CREATE TABLE IF NOT EXISTS sla_events (
    id SERIAL PRIMARY KEY,
    grievance_id VARCHAR(30) NOT NULL REFERENCES grievances(grievance_id),
    previous_status VARCHAR(30),
    current_status VARCHAR(30) NOT NULL,
    verified_due_at TIMESTAMPTZ,
    evaluation_timestamp TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    time_remaining_seconds DOUBLE PRECISION,
    idempotency_key VARCHAR(180) NOT NULL UNIQUE,
    details TEXT
);

CREATE TABLE IF NOT EXISTS sla_alerts (
    id SERIAL PRIMARY KEY,
    grievance_id VARCHAR(30) NOT NULL REFERENCES grievances(grievance_id),
    alert_type VARCHAR(30) NOT NULL,
    alert_status VARCHAR(30) NOT NULL DEFAULT 'OPEN',
    notification_status VARCHAR(40) NOT NULL,
    idempotency_key VARCHAR(180) NOT NULL UNIQUE,
    message TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    acknowledged_by VARCHAR(100),
    acknowledged_at TIMESTAMPTZ
);

CREATE TABLE IF NOT EXISTS sla_escalations (
    id SERIAL PRIMARY KEY,
    grievance_id VARCHAR(30) NOT NULL REFERENCES grievances(grievance_id),
    escalation_level VARCHAR(40) NOT NULL,
    recipient_name VARCHAR(120) NOT NULL,
    notification_status VARCHAR(40) NOT NULL,
    idempotency_key VARCHAR(180) NOT NULL UNIQUE,
    action_result TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS ix_sla_events_grievance_id ON sla_events(grievance_id);
CREATE INDEX IF NOT EXISTS ix_sla_events_current_status ON sla_events(current_status);
CREATE INDEX IF NOT EXISTS ix_sla_alerts_grievance_id ON sla_alerts(grievance_id);
CREATE INDEX IF NOT EXISTS ix_sla_alerts_alert_type ON sla_alerts(alert_type);
CREATE INDEX IF NOT EXISTS ix_sla_alerts_alert_status ON sla_alerts(alert_status);
CREATE INDEX IF NOT EXISTS ix_sla_escalations_grievance_id ON sla_escalations(grievance_id);
CREATE INDEX IF NOT EXISTS ix_sla_escalations_level ON sla_escalations(escalation_level);
