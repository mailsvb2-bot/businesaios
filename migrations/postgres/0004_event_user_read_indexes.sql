-- Additive indexes for the existing tenant-scoped event read model.
CREATE INDEX IF NOT EXISTS idx_events_tenant_user_type_ts
    ON events (tenant_id, user_id, event_type, timestamp_ms DESC, event_id DESC);
CREATE INDEX IF NOT EXISTS idx_events_tenant_user_ts
    ON events (tenant_id, user_id, timestamp_ms DESC, event_id DESC);
