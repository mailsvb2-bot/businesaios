-- Match the existing scoped payment read expression exactly. Keep the
-- canonical event store; no projection, cache or additional write path.
CREATE INDEX IF NOT EXISTS idx_events_tenant_user_type_product_ts
    ON events (
        tenant_id, user_id, event_type,
        (COALESCE(
            NULLIF(btrim(payload_json::jsonb #>> '{metadata,product_id}'), ''),
            btrim(payload_json::jsonb ->> 'product_id')
        )),
        timestamp_ms DESC, event_id ASC
    );
