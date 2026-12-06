-- The existing EventStore remains the sole durable owner of XP facts.
-- Reject concurrent duplicate receipts and forks at the database boundary.
-- Existing inconsistent history must be reconciled before migration succeeds.
CREATE UNIQUE INDEX IF NOT EXISTS idx_events_xp_receipt_unique
    ON events (tenant_id,
        (COALESCE(payload_json::jsonb ->> 'business_id', '')),
        (payload_json::jsonb ->> 'connector_id'),
        (payload_json::jsonb ->> 'receipt_id'))
    WHERE event_type = 'business_admin@v1'
      AND payload_json::jsonb ->> 'step' = 'xp_event';

CREATE UNIQUE INDEX IF NOT EXISTS idx_events_xp_observation_revision_unique
    ON events (tenant_id,
        (COALESCE(payload_json::jsonb ->> 'business_id', '')),
        (payload_json::jsonb ->> 'connector_id'),
        (COALESCE(payload_json::jsonb ->> 'customer_ref', '')),
        (payload_json::jsonb #>> '{observation,observation_key}'),
        (payload_json::jsonb #>> '{observation,revision}'))
    WHERE event_type = 'business_admin@v1'
      AND payload_json::jsonb ->> 'step' = 'xp_event'
      AND payload_json::jsonb #>> '{observation,observation_key}' IS NOT NULL;

CREATE UNIQUE INDEX IF NOT EXISTS idx_events_xp_observation_parent_unique
    ON events (tenant_id,
        (COALESCE(payload_json::jsonb ->> 'business_id', '')),
        (payload_json::jsonb ->> 'connector_id'),
        (COALESCE(payload_json::jsonb ->> 'customer_ref', '')),
        (payload_json::jsonb #>> '{observation,observation_key}'),
        (payload_json::jsonb #>> '{observation,supersedes_external_event_id}'))
    WHERE event_type = 'business_admin@v1'
      AND payload_json::jsonb ->> 'step' = 'xp_event'
      AND payload_json::jsonb #>> '{observation,supersedes_external_event_id}' IS NOT NULL;
