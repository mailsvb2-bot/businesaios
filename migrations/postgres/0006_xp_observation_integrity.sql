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


-- Serialize the compare-and-append under the existing EventStore tenant lock.
-- This also protects direct SQL writers that do not use PostgresEventStore.
CREATE OR REPLACE FUNCTION enforce_xp_observation_head() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    incoming jsonb := NEW.payload_json::jsonb;
    previous jsonb;
    revision_num bigint;
BEGIN
    IF NEW.event_type <> 'business_admin@v1'
       OR incoming ->> 'step' IS DISTINCT FROM 'xp_event'
       OR incoming -> 'observation' IS NULL
       OR incoming -> 'observation' = 'null'::jsonb THEN
        RETURN NEW;
    END IF;
    PERFORM pg_advisory_xact_lock(hashtext('event-append:' || NEW.tenant_id));
    revision_num := (incoming #>> '{observation,revision}')::bigint;
    IF revision_num IS NULL OR revision_num < 1
       OR COALESCE(incoming #>> '{observation,observation_key}', '') = ''
       OR COALESCE(incoming ->> 'connector_id', '') = ''
       OR COALESCE(incoming ->> 'external_event_id', '') = '' THEN
        RAISE EXCEPTION 'xp_observation_invalid' USING ERRCODE = '23514';
    END IF;
    IF EXISTS (
        SELECT 1 FROM events AS feedback
        JOIN events AS receipt
          ON receipt.tenant_id = feedback.tenant_id
         AND receipt.event_type = 'business_admin@v1'
         AND receipt.payload_json::jsonb ->> 'step' = 'xp_event'
         AND receipt.payload_json::jsonb ->> 'receipt_id' = feedback.payload_json::jsonb ->> 'receipt_id'
         AND COALESCE(receipt.payload_json::jsonb ->> 'business_id', '') =
             COALESCE(feedback.payload_json::jsonb ->> 'business_id', '')
        WHERE feedback.tenant_id = NEW.tenant_id
          AND feedback.event_type = 'business_admin@v1'
          AND feedback.payload_json::jsonb ->> 'step' = 'xp_feedback'
          AND feedback.payload_json::jsonb ->> 'feedback' = 'revoked'
          AND COALESCE(receipt.payload_json::jsonb ->> 'business_id', '') = COALESCE(incoming ->> 'business_id', '')
          AND receipt.payload_json::jsonb ->> 'connector_id' = incoming ->> 'connector_id'
          AND COALESCE(receipt.payload_json::jsonb ->> 'customer_ref', '') = COALESCE(incoming ->> 'customer_ref', '')
          AND receipt.payload_json::jsonb #>> '{observation,observation_key}' = incoming #>> '{observation,observation_key}'
    ) THEN
        RAISE EXCEPTION 'xp_observation_owner_revoked' USING ERRCODE = '23514';
    END IF;
    SELECT payload_json::jsonb INTO previous
      FROM events
     WHERE tenant_id = NEW.tenant_id
       AND event_type = 'business_admin@v1'
       AND payload_json::jsonb ->> 'step' = 'xp_event'
       AND COALESCE(payload_json::jsonb ->> 'business_id', '') = COALESCE(incoming ->> 'business_id', '')
       AND payload_json::jsonb ->> 'connector_id' = incoming ->> 'connector_id'
       AND COALESCE(payload_json::jsonb ->> 'customer_ref', '') = COALESCE(incoming ->> 'customer_ref', '')
       AND payload_json::jsonb #>> '{observation,observation_key}' = incoming #>> '{observation,observation_key}'
     ORDER BY (payload_json::jsonb #>> '{observation,revision}')::bigint DESC
     LIMIT 1;
    IF previous IS NULL THEN
        IF revision_num <> 1 OR incoming #>> '{observation,supersedes_external_event_id}' IS NOT NULL THEN
            RAISE EXCEPTION 'xp_observation_initial_conflict' USING ERRCODE = '23514';
        END IF;
    ELSIF revision_num <= (previous #>> '{observation,revision}')::bigint
       OR incoming #>> '{observation,supersedes_external_event_id}' IS DISTINCT FROM previous ->> 'external_event_id' THEN
        RAISE EXCEPTION 'xp_observation_head_conflict' USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS trg_events_xp_observation_head ON events;
CREATE TRIGGER trg_events_xp_observation_head
    BEFORE INSERT ON events
    FOR EACH ROW EXECUTE FUNCTION enforce_xp_observation_head();
